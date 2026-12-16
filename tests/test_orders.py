"""Integrasi pesanan Shopee: klien, sinkron, push, dan rute dashboard. Semua panggilan Shopee tiruan (MockTransport)."""

import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from livehost.dashboard.app import Ctx, create_app, hash_password
from livehost.db import Order, PushEvent, make_engine
from livehost.shopee.client import ShopeeClient, ShopTokens, TokenStore, sign, verify_push
from livehost.shopee.orders import OrderSyncJob
from livehost.show.orchestrator import EventBus

KEY = "kunci-partner-uji"
PUSH_URL = "https://live.example.test/shopee/push"


def detail(sn, status, **extra):
    return {"order_sn": sn, "order_status": status, "create_time": 1765000000, "update_time": 1765000100,
            "total_amount": 150000.0, "currency": "IDR", "cod": False, "buyer_username": "budi",
            "shipping_carrier": "SPX Standard", "package_list": [{"package_number": "PKG-" + sn}],
            "item_list": [{"item_id": 1, "model_id": 2, "item_name": "Kaos", "model_name": "Hitam L",
                           "model_sku": "KS-HL", "model_quantity_purchased": 2, "model_discounted_price": 75000.0}],
            # Kalau Shopee mengirim alamat, tetap tidak boleh tersimpan.
            "recipient_address": {"name": "Budi", "phone": "0812", "full_address": "Jl. Contoh 1"}, **extra}


class FakeShopee:
    """Meniru endpoint Shopee v2 yang dipakai, dan mencatat setiap request."""

    def __init__(self):
        self.calls = []
        self.orders = {"A1": detail("A1", "READY_TO_SHIP"), "B2": detail("B2", "PROCESSED"),
                       "C3": detail("C3", "COMPLETED")}
        self.tracking = {"B2": "SPXID000111"}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        q = {k: v[0] for k, v in parse_qs(urlparse(str(req.url)).query).items()}
        path = req.url.path
        self.calls.append((req.method, path, q))
        # Setiap panggilan toko harus bertanda tangan benar.
        if path.startswith("/api/v2/") and "access_token" in q:
            want = sign(KEY, q["partner_id"], path, q["timestamp"], q["access_token"], q["shop_id"])
            assert q["sign"] == want
        if path == "/api/v2/auth/token/get":
            body = json.loads(req.content)
            return httpx.Response(200, json={"access_token": "at-" + body["code"], "refresh_token": "rt",
                                             "expire_in": 14400, "error": ""})
        if path == "/api/v2/order/get_order_list":
            assert q["time_range_field"] == "update_time"
            assert int(q["time_to"]) - int(q["time_from"]) <= 15 * 86400
            sns = sorted(self.orders)
            if not q.get("cursor"):
                return httpx.Response(200, json={"error": "", "response": {
                    "more": True, "next_cursor": "2", "order_list": [{"order_sn": s} for s in sns[:2]]}})
            return httpx.Response(200, json={"error": "", "response": {
                "more": False, "next_cursor": "", "order_list": [{"order_sn": s} for s in sns[2:]]}})
        if path == "/api/v2/order/get_order_detail":
            sns = q["order_sn_list"].split(",")
            assert len(sns) <= 50
            return httpx.Response(200, json={"error": "", "response": {
                "order_list": [self.orders[s] for s in sns if s in self.orders]}})
        if path == "/api/v2/logistics/get_tracking_number":
            return httpx.Response(200, json={"error": "", "response": {
                "tracking_number": self.tracking.get(q["order_sn"], "")}})
        return httpx.Response(404, json={"error": "not_found", "message": path})


def make_client(tmp_path, fake, connected=True):
    store = TokenStore(tmp_path / "tok.enc", Fernet.generate_key().decode())
    if connected:
        store.save(ShopTokens("at", "rt", time.time() + 3600, shop_id=555))
    c = ShopeeClient(1001, KEY, 0, store, "https://partner.test-stable.shopeemobile.com")
    c.http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return c


def test_verify_push():
    body = b'{"code":3,"shop_id":555,"data":{"ordersn":"A1"}}'
    good = hmac.new(KEY.encode(), PUSH_URL.encode() + b"|" + body, hashlib.sha256).hexdigest()
    assert verify_push(KEY, PUSH_URL, body, good)
    assert not verify_push(KEY, PUSH_URL, body + b" ", good)
    assert not verify_push(KEY, PUSH_URL + "x", body, good)
    assert not verify_push(KEY, PUSH_URL, body, None)


def test_shop_id_comes_from_authorization(tmp_path):
    c = make_client(tmp_path, FakeShopee())
    assert c.shop_id == 555


def test_sync_orders_and_tracking(tmp_path, sm):
    fake = FakeShopee()
    job = OrderSyncJob(sm, make_client(tmp_path, fake))
    n = asyncio.run(job.run_once())
    assert job.last_error is None and n == 3
    with sm() as s:
        rows = {o.order_sn: o for o in s.query(Order)}
    assert rows["A1"].status == "READY_TO_SHIP" and rows["A1"].tracking_number is None
    assert rows["B2"].tracking_number == "SPXID000111"  # PROCESSED: resi diambil
    assert rows["C3"].tracking_number is None  # COMPLETED: tidak diminta
    assert rows["A1"].items[0] == {"item_id": 1, "model_id": 2, "name": "Kaos", "variant": "Hitam L",
                                   "sku": "KS-HL", "qty": 2, "price": 75000.0}
    assert rows["A1"].buyer_username == "budi" and rows["A1"].total_amount == 150000.0
    # Alamat pembeli tidak disimpan di kolom mana pun.
    assert "Jl. Contoh" not in json.dumps({c.name: str(getattr(rows["A1"], c.name)) for c in Order.__table__.columns})
    tracked = [c for c in fake.calls if c[1].endswith("get_tracking_number")]
    assert [c[2]["order_sn"] for c in tracked] == ["B2"] and tracked[0][2]["package_number"] == "PKG-B2"
    # Putaran kedua hanya mengambil perubahan sejak putaran pertama (dengan tumpang tindih 10 menit).
    first_from = int(next(c[2]["time_from"] for c in fake.calls if c[1].endswith("get_order_list")))
    asyncio.run(job.run_once())
    last_from = int([c[2]["time_from"] for c in fake.calls if c[1].endswith("get_order_list")][-1])
    assert last_from > first_from + 14 * 86400


def test_sync_skips_when_not_connected(tmp_path, sm):
    job = OrderSyncJob(sm, make_client(tmp_path, FakeShopee(), connected=False))
    asyncio.run(job.run_once())
    assert "belum dihubungkan" in job.last_error


def test_push_updates_order_and_tracking(tmp_path, sm):
    fake = FakeShopee()
    job = OrderSyncJob(sm, make_client(tmp_path, fake))
    asyncio.run(job.run_once())
    fake.orders["A1"] = detail("A1", "PROCESSED")
    with sm() as s:
        s.add(PushEvent(id=1, code=3, data={}))
        s.add(PushEvent(id=2, code=4, data={}))
        s.commit()
    asyncio.run(job.handle_push(1, 3, {"ordersn": "A1", "status": "PROCESSED"}))
    asyncio.run(job.handle_push(2, 4, {"ordersn": "A1", "tracking_no": "SPXID999"}))
    with sm() as s:
        a1 = s.get(Order, "A1")
        assert a1.status == "PROCESSED" and a1.tracking_number == "SPXID999"
        assert all(e.handled_at and not e.error for e in s.query(PushEvent))


def test_old_order_table_gets_new_columns(tmp_path):
    url = f"sqlite:///{tmp_path}/lama.db"
    with create_engine(url).begin() as conn:
        conn.execute(text("CREATE TABLE order_rec (order_sn VARCHAR(64) PRIMARY KEY, create_time DATETIME, "
                          "total_amount FLOAT, status VARCHAR(40))"))
        conn.execute(text("INSERT INTO order_rec VALUES ('LAMA', '2026-12-01 00:00:00', 1000, 'COMPLETED')"))
    engine = make_engine(url)
    with engine.connect() as conn:
        cols = [r[1] for r in conn.execute(text("PRAGMA table_info(order_rec)"))]
        assert {"tracking_number", "items", "buyer_username"} <= set(cols)
        assert conn.execute(text("SELECT status FROM order_rec")).scalar() == "COMPLETED"


def app_client(settings, sm, monkeypatch, shopee, orders=None):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "rahasia-sesi-uji")
    settings.shopee_redirect_url = "https://live.example.test/shopee/callback"
    settings.shopee_push_url = PUSH_URL
    return TestClient(create_app(Ctx(settings, sm, EventBus(), None, shopee, orders)))


def test_push_route_checks_signature(tmp_path, settings, sm, monkeypatch):
    c = app_client(settings, sm, monkeypatch, make_client(tmp_path, FakeShopee()))
    body = json.dumps({"code": 3, "shop_id": 555, "timestamp": 1, "data": {"ordersn": "A1"}}).encode()
    sig = hmac.new(KEY.encode(), PUSH_URL.encode() + b"|" + body, hashlib.sha256).hexdigest()
    assert c.post("/shopee/push", content=body, headers={"Authorization": "salah"}).status_code == 401
    r = c.post("/shopee/push", content=body, headers={"Authorization": sig})
    assert r.status_code == 204 and r.content == b""
    with sm() as s:
        ev = s.query(PushEvent).one()
        assert ev.code == 3 and ev.data == {"ordersn": "A1"}


def test_connect_and_callback(tmp_path, settings, sm, monkeypatch):
    fake = FakeShopee()
    client = make_client(tmp_path, fake, connected=False)
    c = app_client(settings, sm, monkeypatch, client)
    assert c.get("/shopee/connect", follow_redirects=False).status_code == 401  # harus login
    c.post("/api/login", json={"password": "rahasia-panjang"})
    assert c.get("/api/shopee/status").json()["connected"] is False
    r = c.get("/shopee/connect", follow_redirects=False)
    assert r.status_code == 303
    auth = parse_qs(urlparse(r.headers["location"]).query)
    redirect = auth["redirect"][0]
    assert redirect.startswith("https://live.example.test/shopee/callback?state=")
    state = parse_qs(urlparse(redirect).query)["state"][0]
    # state tidak bisa dipakai sebagai cookie login.
    anon = app_client(settings, sm, monkeypatch, client)
    anon.cookies.set("lh_session", state)
    assert anon.get("/api/state").status_code == 401
    assert anon.get("/shopee/callback?state=palsu&code=x&shop_id=555").status_code == 400
    # Callback datang tanpa cookie (SameSite=Strict), cukup dengan state yang valid.
    r = anon.get(f"/shopee/callback?state={state}&code=kode1&shop_id=555", follow_redirects=False)
    assert r.status_code == 303 and "terhubung" in r.headers["location"]
    t = client.tokens.load()
    assert t.access_token == "at-kode1" and t.shop_id == 555
    st = c.get("/api/shopee/status").json()
    assert st["connected"] and st["shop_id"] == 555


def test_orders_api(tmp_path, settings, sm, monkeypatch):
    client = make_client(tmp_path, FakeShopee())
    job = OrderSyncJob(sm, client)
    c = app_client(settings, sm, monkeypatch, client, job)
    c.post("/api/login", json={"password": "rahasia-panjang"})
    assert c.post("/api/orders/sync").json() == {"ok": True, "changed": 3}
    rows = c.get("/api/orders?status=PROCESSED").json()
    assert [r["order_sn"] for r in rows] == ["B2"] and rows[0]["tracking_number"] == "SPXID000111"
    assert [r["order_sn"] for r in c.get("/api/orders?q=SPXID000111").json()] == ["B2"]
    st = c.get("/api/shopee/status").json()
    assert st["orders"]["counts"] == {"READY_TO_SHIP": 1, "PROCESSED": 1, "COMPLETED": 1}


def test_shopee_not_configured(settings, sm, monkeypatch):
    c = app_client(settings, sm, monkeypatch, None)
    c.post("/api/login", json={"password": "rahasia-panjang"})
    assert c.get("/api/shopee/status").json()["configured"] is False
    assert c.get("/shopee/connect", follow_redirects=False).status_code == 409
    assert c.post("/shopee/push", content=b"{}").status_code == 401
