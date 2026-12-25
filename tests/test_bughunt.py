"""Uji regresi untuk temuan pemeriksaan keamanan dan bug (Desember 2026)."""
import threading
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from livehost.dashboard.app import Ctx, LoginGuard, create_app, hash_password, read_user_token
from livehost.db import AdminUser, Order
from livehost.show.orchestrator import EventBus
from tests.test_orders import FakeShopee, app_client, detail, login, make_market


def make(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "kunci-sesi")
    return create_app(Ctx(settings, sm, EventBus(), None))


def test_malformed_token_is_401_not_500(settings, sm, monkeypatch):
    assert read_user_token("k", "1.1.1.é") is None and read_user_token("k", "١.1.1.x") is None
    c = TestClient(make(settings, sm, monkeypatch))
    c.cookies.set("lh_session", "1.1.1.zz")
    assert c.get("/api/me").json()["logged_in"] is False
    assert c.get("/tiktok/callback?state=1.0.1.%C3%A9&code=x").status_code < 500


def test_login_throttled_per_ip(settings, sm, monkeypatch):
    c = TestClient(make(settings, sm, monkeypatch))
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    for _ in range(5):
        assert c.post("/api/login", json={"password": "salah"}).status_code == 401
    assert c.post("/api/login", json={"password": "salah"}).status_code == 401  # ke-6: mulai dikunci
    assert c.post("/api/login", json={"password": "rahasia-panjang"}).status_code == 429
    other = TestClient(make(settings, sm, monkeypatch), headers={"x-forwarded-for": "203.0.113.9"})
    assert other.post("/api/login", json={"password": "rahasia-panjang"}).status_code == 200


async def _no_sleep(*_):
    return None


def test_guard_backoff_doubles_and_resets():
    g = LoginGuard(free=2, base=10, cap=40)
    for _ in range(3):
        g.failed("ip")
    assert 9 < g.wait_left("ip") <= 10
    g.failed("ip")
    assert 19 < g.wait_left("ip") <= 20
    g.ok("ip")
    assert g.wait_left("ip") == 0


def test_logout_kills_token_and_reactivation_does_not_revive(settings, sm, monkeypatch):
    app = make(settings, sm, monkeypatch)
    c = TestClient(app)
    c.post("/api/login", json={"password": "rahasia-panjang"})
    token = c.cookies.get("lh_session")
    c.post("/api/logout")
    replay = TestClient(app)
    replay.cookies.set("lh_session", token)
    assert replay.get("/api/me").json()["logged_in"] is False
    # admin piket: nonaktif lalu aktif lagi, cookie lama tetap mati
    c.post("/api/login", json={"password": "rahasia-panjang"})
    assert c.post("/api/users", json={"username": "piket", "name": "Piket", "role": "admin",
                                     "password": "password-piket-1"}).status_code in (200, 201)
    p = TestClient(app)
    assert p.post("/api/login", json={"username": "piket", "password": "password-piket-1"}).status_code in (200, 201)
    with sm() as s:
        pid = s.query(AdminUser).filter_by(username="piket").one().id
    c.patch(f"/api/users/{pid}", json={"active": False})
    c.patch(f"/api/users/{pid}", json={"active": True})
    assert p.get("/api/state").status_code == 401


def test_two_owners_cannot_remove_each_other_at_once(settings, sm, monkeypatch):
    app = make(settings, sm, monkeypatch)
    a = TestClient(app)
    a.post("/api/login", json={"password": "rahasia-panjang"})
    a.post("/api/users", json={"username": "own2", "name": "Dua", "role": "pemilik", "password": "password-dua-12"})
    b = TestClient(app)
    b.post("/api/login", json={"username": "own2", "password": "password-dua-12"})
    with sm() as s:
        ids = {u.username: u.id for u in s.query(AdminUser)}
    res = []
    ts = [threading.Thread(target=lambda c, uid: res.append(c.patch(f"/api/users/{uid}", json={"active": False}).status_code),
                           args=args) for args in ((a, ids["own2"]), (b, ids["admin"]))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    with sm() as s:
        assert s.query(AdminUser).filter_by(role="pemilik", active=True).count() >= 1
    assert sorted(res) in ([200, 400], [200, 401], [200, 403])


def test_bad_filters_and_limits_are_4xx(settings, sm, monkeypatch):
    c = TestClient(make(settings, sm, monkeypatch))
    c.post("/api/login", json={"password": "rahasia-panjang"})
    for q in ("date_from=abc", "date_from=2026-13-01", "days=99999999", "date_to=9999-12-31", "limit=-1"):
        assert c.get("/api/orders?" + q).status_code in (400, 422), q
    assert c.get("/api/audit?limit=0").status_code == 422
    assert c.put("/api/sku-packs/%20", json={"pcs_per_carton": 5}).status_code == 400
    assert c.put("/api/sku-packs/" + "x" * 200, json={"pcs_per_carton": 5}).status_code == 400


def test_csv_neutralises_formulas_and_uses_wib(settings, sm, monkeypatch):
    fake = FakeShopee()
    fake.orders["Z9"] = detail("Z9", "READY_TO_SHIP", buyer_username="=HYPERLINK(\"http://x\")", item_list=[
        {"item_id": 1, "model_id": 2, "item_name": "+cmd|calc", "model_name": "@SUM(1)", "model_sku": "-MH",
         "model_quantity_purchased": 1, "model_discounted_price": 1000.0}])
    app, market, _ = make_market(sm, fake)
    c = app_client(settings, sm, monkeypatch, app, market)
    login(c)
    c.post("/api/orders/sync")
    body = c.get("/api/orders.csv").text
    row = next(line for line in body.splitlines() if line.startswith("Z9"))
    assert "'=HYPERLINK" in row and "'+cmd|calc" in row and "'@SUM(1)" in row and "'-MH" in row
    assert "+00:00" not in row  # tanggal ditulis dalam WIB


def test_today_filter_counts_early_morning_wib(settings, sm, monkeypatch):
    c = TestClient(make(settings, sm, monkeypatch))
    c.post("/api/login", json={"password": "rahasia-panjang"})
    wib = timezone(timedelta(hours=7))
    early = datetime.now(wib).replace(hour=0, minute=30, second=0, microsecond=0)
    with sm() as s:
        s.add(Order(order_sn="PAGI", status="READY_TO_SHIP", create_time=early.astimezone(timezone.utc), total_amount=0, items=[]))
        s.commit()
    assert [o["order_sn"] for o in c.get("/api/orders?days=1").json()] == ["PAGI"]
    d = early.date().isoformat()
    assert len(c.get(f"/api/orders?date_from={d}&date_to={d}").json()) == 1


def test_buyer_orders_counted_once_per_order(settings, sm, monkeypatch):
    fake = FakeShopee()
    fake.orders = {"M1": detail("M1", "READY_TO_SHIP", buyer_username="ani", item_list=[
        {"item_id": 1, "model_id": 2, "item_name": "Kaos", "model_name": "M", "model_sku": "",
         "model_quantity_purchased": 1, "model_discounted_price": 10.0},
        {"item_id": 1, "model_id": 3, "item_name": "Kaos", "model_name": "L", "model_sku": "",
         "model_quantity_purchased": 1, "model_discounted_price": 10.0}])}
    app, market, _ = make_market(sm, fake)
    c = app_client(settings, sm, monkeypatch, app, market)
    login(c)
    c.post("/api/orders/sync")
    row = c.get("/api/orders/rekap").json()["rows"][0]
    assert row["buyers"][0]["orders"] == 1 and row["order_count"] == 1


def test_to_ship_counts_processed(settings, sm, monkeypatch):
    fake = FakeShopee()
    fake.orders = {"P1": detail("P1", "PROCESSED"), "P2": detail("P2", "READY_TO_SHIP"), "P3": detail("P3", "SHIPPED")}
    app, market, _ = make_market(sm, fake)
    c = app_client(settings, sm, monkeypatch, app, market)
    login(c)
    c.post("/api/orders/sync")
    assert c.get("/api/shops").json()["shops"][0]["to_ship"] == 2


def test_websocket_rejects_with_4401(settings, sm, monkeypatch):
    import pytest
    from starlette.websockets import WebSocketDisconnect

    c = TestClient(make(settings, sm, monkeypatch))
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/ws") as ws:
            ws.receive_json()
    assert e.value.code == 4401


def test_security_headers_and_cross_origin_post(settings, sm, monkeypatch):
    c = TestClient(make(settings, sm, monkeypatch))
    r = c.get("/")
    assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors" in r.headers["content-security-policy"]
    assert c.post("/api/login", json={"password": "rahasia-panjang"},
                  headers={"origin": "https://evil.hasseedev.com"}).status_code == 403
    assert c.post("/api/login", json={"password": "rahasia-panjang"},
                  headers={"origin": "http://testserver"}).status_code == 200
