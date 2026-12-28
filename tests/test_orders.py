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
from livehost.db import AdminUser, MarketShop, Order, PushEvent, make_engine
from livehost.market.sync import MarketSync
from livehost.market.vault import ShopVault
from livehost.shopee.client import ShopeeApp, ShopeeClient, ShopTokens, TokenStore, sign, verify_push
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
        self.shop_of: dict[str, int] = {}  # order_sn -> shop_id; default toko 555
        self.refresh_fails = False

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
            extra = {"shop_id_list": [555, 777]} if "main_account_id" in body else {}
            return httpx.Response(200, json={"access_token": "at-" + body["code"], "refresh_token": "rt",
                                             "expire_in": 14400, "error": "", **extra})
        if path == "/api/v2/auth/access_token/get":
            if self.refresh_fails:
                return httpx.Response(200, json={"error": "error_auth", "message": "Invalid refresh_token"})
            return httpx.Response(200, json={"access_token": "at-baru", "refresh_token": "rt-baru",
                                             "expire_in": 14400, "error": ""})
        if path == "/api/v2/shop/get_shop_info":
            return httpx.Response(200, json={"error": "", "shop_name": f"Toko {q['shop_id']}", "region": "ID"})
        if path == "/api/v2/order/get_order_list":
            assert q["time_range_field"] == "update_time"
            assert int(q["time_to"]) - int(q["time_from"]) <= 15 * 86400
            sns = sorted(sn for sn in self.orders if str(self.shop_of.get(sn, 555)) == q["shop_id"])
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


def make_market(sm, fake, shops=(555,)):
    vault = ShopVault(sm, Fernet.generate_key().decode())
    app = ShopeeApp(1001, KEY, vault, "https://partner.test-stable.shopeemobile.com")
    app.http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    for sid in shops:
        vault.save_shop("shopee", sid, {"access_token": "at", "refresh_token": "rt", "expire_at": time.time() + 3600},
                        expire_at=time.time() + 3600, name=f"Toko {sid}")
    return app, MarketSync(sm, vault, app, None), vault


def app_client(settings, sm, monkeypatch, shopee=None, market=None, tiktok=None):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "rahasia-sesi-uji")
    settings.shopee_redirect_url = "https://live.example.test/shopee/callback"
    settings.shopee_push_url = PUSH_URL
    settings.tiktok_redirect_url = "https://live.example.test/tiktok/callback"
    return TestClient(create_app(Ctx(settings, sm, EventBus(), None, shopee, market, tiktok)))


def login(c, user="admin"):
    assert c.post("/api/login", json={"username": user, "password": "rahasia-panjang"}).status_code == 200


def test_push_route_checks_signature(settings, sm, monkeypatch):
    fake = FakeShopee()
    app, market, _ = make_market(sm, fake)
    c = app_client(settings, sm, monkeypatch, app, market)
    body = json.dumps({"code": 3, "shop_id": 555, "timestamp": 1, "data": {"ordersn": "A1"}}).encode()
    sig = hmac.new(KEY.encode(), PUSH_URL.encode() + b"|" + body, hashlib.sha256).hexdigest()
    # Tombol Verify di Shopee Console: selalu 200 dengan body kosong, tapi push tanpa tanda tangan sah tidak diproses.
    for h in ({"Authorization": "salah"}, {}):
        r = c.post("/shopee/push", content=body, headers=h, follow_redirects=False)
        assert r.status_code == 200 and r.content == b"" and "set-cookie" not in r.headers
    with sm() as s:
        assert s.query(PushEvent).count() == 0 and s.get(Order, "A1") is None
    r = c.post("/shopee/push", content=body, headers={"Authorization": sig})
    assert r.status_code == 200 and r.content == b""
    with sm() as s:
        ev = s.query(PushEvent).one()
        assert ev.code == 3 and ev.data == {"ordersn": "A1"} and ev.platform == "shopee"
        assert s.get(Order, "A1").shop_id == "555"  # push langsung menarik pesanan itu


def test_push_uses_its_own_key(settings, sm, monkeypatch):
    app, market, vault = make_market(sm, FakeShopee())
    own = ShopeeApp(app.partner_id, KEY, vault, push_key="kunci-push")
    c = app_client(settings, sm, monkeypatch, own, None)
    body = json.dumps({"code": 0, "data": {"verify_info": "uji"}}).encode()
    for key, n in ((KEY, 0), ("kunci-push", 1)):  # partner_key untuk API tidak lagi berlaku untuk push
        sig = hmac.new(key.encode(), PUSH_URL.encode() + b"|" + body, hashlib.sha256).hexdigest()
        r = c.post("/shopee/push", content=body, headers={"Authorization": sig})
        assert r.status_code == 200 and r.content == b""
        with sm() as s:
            assert s.query(PushEvent).count() == n
    bad = b"[1, 2"
    sig = hmac.new(b"kunci-push", PUSH_URL.encode() + b"|" + bad, hashlib.sha256).hexdigest()
    assert c.post("/shopee/push", content=bad, headers={"Authorization": sig}).status_code == 200


def connect_shop(c, anon, shop_id, code):
    r = c.get("/shopee/connect", follow_redirects=False)
    assert r.status_code == 303
    redirect = parse_qs(urlparse(r.headers["location"]).query)["redirect"][0]
    assert redirect.startswith("https://live.example.test/shopee/callback?state=")
    state = parse_qs(urlparse(redirect).query)["state"][0]
    return state, anon.get(f"/shopee/callback?state={state}&code={code}&shop_id={shop_id}", follow_redirects=False)


def test_connect_several_shops_one_click_each(settings, sm, monkeypatch):
    fake = FakeShopee()
    app, market, vault = make_market(sm, fake, shops=())
    c = app_client(settings, sm, monkeypatch, app, market)
    assert c.get("/shopee/connect", follow_redirects=False).status_code == 401  # harus login
    login(c)
    assert c.get("/api/shops").json()["shops"] == []
    anon = app_client(settings, sm, monkeypatch, app, market)
    state, r = connect_shop(c, anon, 555, "k1")
    # Callback datang tanpa cookie (SameSite=Strict), cukup dengan state yang valid.
    assert r.status_code == 303 and "toko=terhubung" in r.headers["location"] and "Toko%20555" in r.headers["location"]
    assert r.headers["location"].endswith("#pengaturan")
    _, r = connect_shop(c, anon, 777, "k2")
    assert "toko=terhubung" in r.headers["location"]
    shops = c.get("/api/shops").json()["shops"]
    assert [(s["shop_id"], s["name"], s["status"], s["connected_by"]) for s in shops] == [
        ("555", "Toko 555", "terhubung", "admin"), ("777", "Toko 777", "terhubung", "admin")]
    assert [s["is_live"] for s in shops] == [True, False]  # toko pertama jadi toko live (aturan 4)
    assert vault.tokens("shopee", 777)["access_token"] == "at-k2"
    with sm() as s:  # token terenkripsi di database
        assert all("at-k" not in (m.token_enc or "") for m in s.query(MarketShop))
    # state tidak bisa dipakai sebagai cookie login, dan state palsu ditolak.
    anon.cookies.set("lh_session", state)
    assert anon.get("/api/state").status_code == 401
    assert anon.get("/shopee/callback?state=palsu&code=x&shop_id=555").status_code == 400
    r = anon.get(f"/shopee/callback?state={state}&code=x", follow_redirects=False)
    assert "toko=gagal" in r.headers["location"]


def test_admin_piket_cannot_connect_or_disconnect(settings, sm, monkeypatch):
    app, market, vault = make_market(sm, FakeShopee())
    c = app_client(settings, sm, monkeypatch, app, market)
    login(c)
    assert c.post("/api/users", json={"username": "rina", "name": "Rina", "role": "admin",
                                      "password": "rahasia-panjang"}).status_code == 201
    r2 = app_client(settings, sm, monkeypatch, app, market)
    login(r2, "rina")
    assert r2.get("/shopee/connect", follow_redirects=False).status_code == 403
    sid = r2.get("/api/shops").json()["shops"][0]["id"]
    assert r2.delete(f"/api/shops/{sid}").status_code == 403
    assert r2.post(f"/api/shops/{sid}/sync").json()["ok"] is True  # sinkron boleh untuk admin piket


def test_main_account_brings_all_shops(settings, sm, monkeypatch):
    app, market, vault = make_market(sm, FakeShopee(), shops=())
    asyncio.run(app.connect("km", main_account_id=9, by="admin"))
    assert sorted(r.shop_id for r in vault.shops("shopee")) == ["555", "777"]


def test_orders_from_all_shops(settings, sm, monkeypatch):
    fake = FakeShopee()
    fake.shop_of["C3"] = 777
    app, market, vault = make_market(sm, fake, shops=(555, 777))
    c = app_client(settings, sm, monkeypatch, app, market)
    login(c)
    r = c.post("/api/orders/sync").json()
    assert r == {"ok": True, "changed": 3, "errors": []}
    assert [o["order_sn"] for o in c.get("/api/orders?shop=777").json()] == ["C3"]
    rows = c.get("/api/orders?status=PROCESSED").json()
    assert [(o["order_sn"], o["platform"], o["shop_name"]) for o in rows] == [("B2", "shopee", "Toko 555")]
    assert rows[0]["tracking_number"] == "SPXID000111"
    assert [o["order_sn"] for o in c.get("/api/orders?q=SPXID000111").json()] == ["B2"]
    assert c.get("/api/orders?platform=tiktok").json() == []
    st = c.get("/api/shops").json()
    assert st["orders"]["counts"] == {"READY_TO_SHIP": 1, "PROCESSED": 1, "COMPLETED": 1}
    assert {s["shop_id"]: s["last_sync_count"] for s in st["shops"]} == {"555": 2, "777": 1}


def test_disconnect_and_lost_authorization(settings, sm, monkeypatch):
    fake = FakeShopee()
    app, market, vault = make_market(sm, fake, shops=(555, 777))
    c = app_client(settings, sm, monkeypatch, app, market)
    login(c)
    shops = {s["shop_id"]: s["id"] for s in c.get("/api/shops").json()["shops"]}
    assert c.delete(f"/api/shops/{shops['777']}").json() == {"ok": True}
    assert [s["shop_id"] for s in c.get("/api/shops").json()["shops"]] == ["555"]
    assert vault.get("shopee", 777).token_enc is None  # token dibuang
    # Shopee mencabut izin toko 555 (push kode 2).
    asyncio.run(market.handle_shopee_push(None, 2, 555, {}))
    s555 = c.get("/api/shops").json()["shops"][0]
    assert s555["status"] == "perlu_login" and "Hubungkan ulang" in s555["last_error"]
    assert c.post(f"/api/shops/{shops['555']}/sync").status_code == 409


def test_expired_refresh_marks_shop(settings, sm, monkeypatch):
    fake = FakeShopee()
    fake.refresh_fails = True
    app, market, vault = make_market(sm, fake, shops=())
    vault.save_shop("shopee", 555, {"access_token": "at", "refresh_token": "rt", "expire_at": time.time() - 10},
                    expire_at=time.time() - 10, name="Toko 555")
    asyncio.run(market.run_once())
    row = vault.get("shopee", 555)
    assert row.status == "perlu_login"


def test_legacy_token_file_moves_to_database(tmp_path, sm):
    key = Fernet.generate_key().decode()
    TokenStore(tmp_path / "shop_tokens.enc", key).save(ShopTokens("at-lama", "rt-lama", time.time() + 3600, 555))
    vault = ShopVault(sm, key)
    assert vault.import_legacy_file(tmp_path / "shop_tokens.enc", 0)
    assert vault.tokens("shopee", 555)["access_token"] == "at-lama"
    assert not (tmp_path / "shop_tokens.enc").exists() and (tmp_path / "shop_tokens.enc.dipindah").exists()


def test_not_configured(settings, sm, monkeypatch):
    c = app_client(settings, sm, monkeypatch)
    login(c)
    st = c.get("/api/shops").json()
    assert st["shopee"]["configured"] is False and st["tiktok"]["configured"] is False and st["shops"] == []
    assert c.get("/shopee/connect", follow_redirects=False).status_code == 409
    assert c.get("/tiktok/connect", follow_redirects=False).status_code == 409
    r = c.post("/shopee/push", content=b"{}")
    assert r.status_code == 200 and r.content == b""
    assert c.post("/tiktok/webhook", content=b"{}").status_code == 401


def test_rekap_per_sku_with_cartons_and_csv(settings, sm, monkeypatch):
    fake = FakeShopee()
    fake.orders["D4"] = detail("D4", "READY_TO_SHIP", buyer_username="sari", item_list=[
        {"item_id": 1, "model_id": 2, "item_name": "Kaos", "model_name": "Hitam L", "model_sku": "KS-HL",
         "model_quantity_purchased": 10, "model_discounted_price": 70000.0},
        {"item_id": 3, "model_id": 4, "item_name": "Topi", "model_name": "", "model_sku": "TP-01",
         "model_quantity_purchased": 1, "model_discounted_price": 20000.0}])
    fake.orders["E5"] = detail("E5", "CANCELLED")  # batal: tidak dihitung
    app, market, _ = make_market(sm, fake)
    c = app_client(settings, sm, monkeypatch, app, market)
    login(c)
    c.post("/api/orders/sync")
    r = c.get("/api/orders/rekap").json()
    ks = next(x for x in r["rows"] if x["sku"] == "KS-HL")
    # A1, B2, C3: 2 pcs @75.000 dari budi; D4: 10 pcs @70.000 dari sari
    assert ks["pcs"] == 16 and ks["nominal"] == 6 * 75000 + 10 * 70000 and ks["order_count"] == 4
    assert [b["name"] for b in ks["buyers"]] == ["sari", "budi"] and ks["buyers"][0]["pcs"] == 10
    assert ks["cartons"] is None and r["totals"]["skus_without_carton"] == 2
    assert r["rows"][0]["sku"] == "KS-HL"  # urut nominal terbesar
    assert c.put("/api/sku-packs/KS-HL", json={"pcs_per_carton": 0}).status_code == 400
    assert c.put("/api/sku-packs/KS-HL", json={"pcs_per_carton": 12}).json() == {"ok": True}
    ks = next(x for x in c.get("/api/orders/rekap").json()["rows"] if x["sku"] == "KS-HL")
    assert (ks["pcs_per_carton"], ks["cartons"], ks["loose_pcs"]) == (12, 1, 4)
    assert c.get("/api/orders/rekap?shop=999").json()["rows"] == []
    assert c.get("/api/orders?days=1").json() == []  # semua pesanan uji dibuat Desember 2025
    assert len(c.get("/api/orders?date_from=2025-12-06&date_to=2025-12-06").json()) == 5
    csv_text = c.get("/api/orders.csv").text
    assert csv_text.lstrip("\ufeff").splitlines()[0].startswith("no_pesanan,platform,toko") and "TP-01" in csv_text
    shops = c.get("/api/shops").json()["shops"]
    assert shops[0]["orders"] == 5 and shops[0]["to_ship"] == 3  # A1, B2 (PROCESSED), D4
