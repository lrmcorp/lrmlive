from fastapi.testclient import TestClient

from livehost.dashboard.app import Ctx, check_token, create_app, hash_password, make_token, verify_password
from livehost.show.orchestrator import EventBus


def test_password_and_token():
    h = hash_password("rahasia-panjang")
    assert verify_password("rahasia-panjang", h) and not verify_password("salah", h)
    t = make_token("s")
    assert check_token("s", t) and not check_token("lain", t)


def test_login_required(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    c = TestClient(create_app(Ctx(settings, sm, EventBus(), None)))
    assert c.get("/api/state").status_code == 401
    assert c.get("/api/me").json() == {"logged_in": False}
    assert c.post("/api/login", json={"password": "salah"}).status_code == 401
    assert c.post("/api/login", json={"password": "rahasia-panjang"}).status_code == 200
    assert c.get("/api/state").json() == {"state": "idle"}
    assert c.get("/api/me").json() == {"logged_in": True}
    assert c.get("/api/report/999/csv").status_code == 404
    assert c.post("/api/say", json={"text": "halo"}).status_code == 409  # live belum jalan


def test_report_csv_download(settings, sm, monkeypatch):
    from livehost.db import LiveSession
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    with sm() as s:
        s.add(LiveSession(shop_id=111, title="uji"))
        s.commit()
        sid = s.query(LiveSession).one().id
    c = TestClient(create_app(Ctx(settings, sm, EventBus(), None)))
    c.post("/api/login", json={"password": "rahasia-panjang"})
    r = c.get(f"/api/report/{sid}/csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert f"laporan-sesi-{sid}.csv" in r.headers["content-disposition"]
