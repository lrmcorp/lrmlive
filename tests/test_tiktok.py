"""Integrasi TikTok Shop: signature, login penjual, banyak toko, sinkron pesanan, dan webhook. Server TikTok tiruan."""

import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
from cryptography.fernet import Fernet

from livehost.db import MarketShop, Order, PushEvent
from livehost.market.sync import MarketSync
from livehost.market.vault import ShopVault
from livehost.tiktok.client import TikTokApp, sign, verify_webhook
from tests.test_orders import app_client, login

APP_KEY, SECRET = "29a39d", "rahasia-app-tiktok"


def test_sign_follows_documented_string():
    # Contoh string dari dokumentasi: path + app_key + timestamp, dibungkus app_secret di depan dan belakang.
    want = hmac.new(SECRET.encode(), f"{SECRET}/authorization/202309/shopsapp_key29a39dtimestamp1623812664{SECRET}"
                    .encode(), hashlib.sha256).hexdigest()
    got = sign("/authorization/202309/shops", {"timestamp": 1623812664, "app_key": "29a39d", "sign": "x",
                                               "access_token": "y"}, "", SECRET)
    assert got == want
    body = '{"a":1}'
    want = hmac.new(SECRET.encode(), f"{SECRET}/order/202309/orders/searchapp_key29a39dpage_size50"
                    f"shop_cipherCIPHtimestamp1{body}{SECRET}".encode(), hashlib.sha256).hexdigest()
    assert sign("/order/202309/orders/search", {"app_key": APP_KEY, "timestamp": 1, "page_size": 50,
                                                 "shop_cipher": "CIPH"}, body, SECRET) == want


def test_verify_webhook():
    body = b'{"type":1,"shop_id":"7001","data":{"order_id":"5001"}}'
    good = hmac.new(SECRET.encode(), APP_KEY.encode() + body, hashlib.sha256).hexdigest()
    assert verify_webhook(APP_KEY, SECRET, body, good)
    assert not verify_webhook(APP_KEY, SECRET, body + b" ", good)
    assert not verify_webhook(APP_KEY, SECRET, body, None)


def tt_order(oid, status, **extra):
    line = {"id": "L" + oid, "product_id": "P1", "product_name": "Kaos", "sku_id": "S1", "sku_name": "Hitam, L",
            "seller_sku": "KS-HL", "sale_price": "75000", "package_id": "PK" + oid}
    return {"id": oid, "status": status, "create_time": 1765000000, "update_time": 1765000100,
            "payment": {"currency": "IDR", "total_amount": "150000"}, "is_cod": False,
            "line_items": [line, {**line, "id": "L2" + oid}],
            "recipient_address": {"name": "Budi", "phone_number": "0812", "full_address": "Jl. Contoh 1"}, **extra}


class FakeTikTok:
    def __init__(self):
        self.calls = []
        self.orders = {"7001": [tt_order("5001", "AWAITING_SHIPMENT"),
                                tt_order("5002", "IN_TRANSIT", tracking_number="JX123", shipping_provider="J&T")],
                       "7002": [tt_order("6001", "COMPLETED")]}
        self.token_n = 0
        self.expire_in = 7 * 86400

    def __call__(self, req: httpx.Request) -> httpx.Response:
        u = urlparse(str(req.url))
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.calls.append((req.method, u.path, q))
        if u.netloc == "auth.test":
            assert q["app_key"] == APP_KEY and q["app_secret"] == SECRET
            self.token_n += 1
            if u.path == "/api/v2/token/get":
                assert q["grant_type"] == "authorized_code" and q["auth_code"] == "kode-tt"
            else:
                assert u.path == "/api/v2/token/refresh" and q["grant_type"] == "refresh_token"
            return httpx.Response(200, json={"code": 0, "message": "success", "data": {
                "access_token": f"tt-at-{self.token_n}", "refresh_token": f"tt-rt-{self.token_n}",
                "access_token_expire_in": int(time.time()) + self.expire_in,
                "refresh_token_expire_in": int(time.time()) + 30 * 86400,
                "open_id": "seller-1", "seller_name": "Penjual Satu", "seller_base_region": "ID"}})
        # API: signature, header token, dan shop_cipher wajib benar.
        body = req.content.decode()
        assert q["sign"] == sign(u.path, q, body, SECRET)
        assert req.headers["x-tts-access-token"].startswith("tt-at-")
        if u.path == "/authorization/202309/shops":
            return httpx.Response(200, json={"code": 0, "data": {"shops": [
                {"id": "7001", "name": "TT Satu", "region": "ID", "cipher": "C1"},
                {"id": "7002", "name": "TT Dua", "region": "ID", "cipher": "C2"}]}})
        shop = {"C1": "7001", "C2": "7002"}[q["shop_cipher"]]
        if u.path == "/order/202309/orders/search":
            b = json.loads(body)
            assert b["update_time_lt"] > b["update_time_ge"]
            orders = self.orders[shop]
            if not q.get("page_token"):
                return httpx.Response(200, json={"code": 0, "data": {"orders": orders[:1], "next_page_token": "p2"}})
            return httpx.Response(200, json={"code": 0, "data": {"orders": orders[1:], "next_page_token": ""}})
        if u.path == "/order/202309/orders":
            ids = q["ids"].split(",")
            return httpx.Response(200, json={"code": 0, "data": {
                "orders": [o for o in self.orders[shop] if o["id"] in ids]}})
        return httpx.Response(404, json={"code": 404, "message": u.path})


def make_tiktok(sm, fake):
    vault = ShopVault(sm, Fernet.generate_key().decode())
    app = TikTokApp(APP_KEY, SECRET, "svc-9", vault, api_base="https://api.test", auth_base="https://auth.test",
                    authorize_url="https://services.test/open/authorize")
    app.http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return app, MarketSync(sm, vault, None, app), vault


def test_one_login_connects_every_shop_and_syncs(sm):
    fake = FakeTikTok()
    app, market, vault = make_tiktok(sm, fake)
    ids = asyncio.run(app.connect("kode-tt", by="admin"))
    assert ids == ["7001", "7002"]
    rows = {r.shop_id: r for r in vault.shops("tiktok")}
    assert rows["7001"].cipher == "C1" and rows["7002"].name == "TT Dua" and rows["7001"].seller_id == "seller-1"
    assert asyncio.run(market.run_once()) == 3
    with sm() as s:
        o = s.get(Order, "tiktok:5001")
        assert (o.platform, o.shop_id, o.order_id, o.status, o.raw_status) == (
            "tiktok", "7001", "5001", "READY_TO_SHIP", "AWAITING_SHIPMENT")
        assert o.items == [{"item_id": "P1", "model_id": "S1", "name": "Kaos", "variant": "Hitam, L",
                            "sku": "KS-HL", "qty": 2, "price": 75000.0}]
        assert o.total_amount == 150000.0 and o.buyer_username == "Budi" and o.package_number == "PK5001"
        o2 = s.get(Order, "tiktok:5002")
        assert o2.status == "SHIPPED" and o2.tracking_number == "JX123" and o2.shipping_carrier == "J&T"
        assert s.get(Order, "tiktok:6001").shop_id == "7002"
        stored = json.dumps([str(getattr(o, c.name)) for c in Order.__table__.columns])
        assert "Jl. Contoh" not in stored and "0812" not in stored
        assert all("tt-at" not in (m.token_enc or "") for m in s.query(MarketShop))


def test_token_refresh_shared_by_seller_shops(sm):
    fake = FakeTikTok()
    fake.expire_in = 60  # token hampir habis: diperbarui sebelum panggilan berikutnya
    app, market, vault = make_tiktok(sm, fake)
    asyncio.run(app.connect("kode-tt"))
    fake.expire_in = 7 * 86400
    asyncio.run(market.run_once())
    refreshes = [c for c in fake.calls if c[1] == "/api/v2/token/refresh"]
    assert len(refreshes) == 1  # satu refresh untuk dua toko dari penjual yang sama
    assert vault.tokens("tiktok", "7001")["access_token"] == vault.tokens("tiktok", "7002")["access_token"]


def test_connect_callback_and_webhook_routes(settings, sm, monkeypatch):
    fake = FakeTikTok()
    app, market, vault = make_tiktok(sm, fake)
    c = app_client(settings, sm, monkeypatch, None, market, app)
    login(c)
    r = c.get("/tiktok/connect", follow_redirects=False)
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert r.headers["location"].startswith("https://services.test/open/authorize?") and q["service_id"] == ["svc-9"]
    anon = app_client(settings, sm, monkeypatch, None, market, app)
    r = anon.get(f"/tiktok/callback?state={q['state'][0]}&code=kode-tt", follow_redirects=False)
    assert "toko=terhubung" in r.headers["location"] and "TT%20Satu" in r.headers["location"]
    r = anon.get(f"/tiktok/callback?state={q['state'][0]}&error=auth_denied", follow_redirects=False)
    assert "toko=gagal" in r.headers["location"]
    shops = c.get("/api/shops").json()
    assert shops["tiktok"]["configured"] and [s["name"] for s in shops["shops"]] == ["TT Satu", "TT Dua"]
    # Webhook perubahan status langsung menarik pesanan itu.
    fake.orders["7001"][0] = tt_order("5001", "AWAITING_COLLECTION")
    body = json.dumps({"type": 1, "shop_id": "7001", "data": {"order_id": "5001"}}).encode()
    sig = hmac.new(SECRET.encode(), APP_KEY.encode() + body, hashlib.sha256).hexdigest()
    assert c.post("/tiktok/webhook", content=body, headers={"Authorization": "salah"}).status_code == 401
    assert c.post("/tiktok/webhook", content=body, headers={"Authorization": sig}).status_code == 200
    with sm() as s:
        assert s.get(Order, "tiktok:5001").status == "PROCESSED"
        ev = s.query(PushEvent).one()
        assert ev.platform == "tiktok" and ev.handled_at and not ev.error
    rows = c.get("/api/orders?platform=tiktok").json()
    assert {o["order_sn"] for o in rows} >= {"5001"} and rows[0]["shop_name"].startswith("TT")
