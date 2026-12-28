"""Peran Super Admin 1: hanya pesanan. Alamat lain ditolak server, bukan hanya disembunyikan di layar."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from livehost.dashboard.app import PACKING_OK, Ctx, create_app, hash_password
from livehost.show.orchestrator import EventBus

PW = "tim-packing-01"


@pytest.fixture
def pair(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "kunci-sesi")
    app = create_app(Ctx(settings, sm, EventBus(), None))
    own, pack = TestClient(app), TestClient(app)
    assert own.post("/api/login", json={"password": "rahasia-panjang"}).status_code == 200
    r = own.post("/api/users", json={"username": "packing", "name": "Super Admin 1", "role": "packing", "password": PW})
    assert r.status_code == 201 and r.json()["role_label"] == "Super Admin 1"
    assert pack.post("/api/login", json={"username": "packing", "password": PW}).status_code == 200
    return app, own, pack, r.json()["id"]


def test_packing_sees_orders_only(pair):
    _, _, pack, _ = pair
    for path in ("/api/orders", "/api/orders.csv", "/api/orders/rekap", "/api/shops"):
        assert pack.get(path).status_code == 200, path
    assert pack.get("/api/me").json()["user"]["role"] == "packing"
    assert pack.post("/api/orders/sync").status_code == 409  # sampai ke fungsi sinkron: belum ada toko


def test_every_other_route_is_refused(pair):
    app, _, pack, _ = pair
    public = {"/api/login", "/api/logout", "/api/me"}
    seen = 0
    for route in app.routes:
        path = getattr(route, "path", "")
        if not (path.startswith("/api/") or path.endswith("/connect")) or path in public:
            continue
        url = path.replace("{sku:path}", "A1")
        for name in ("{uid}", "{cid}", "{did}", "{sid}", "{row_id}"):
            url = url.replace(name, "1")
        url = url.replace("{kind}", "stok")
        assert "{" not in url, path
        for method in route.methods - {"HEAD", "OPTIONS"}:
            if (method, path) in PACKING_OK:
                continue
            seen += 1
            assert pack.request(method, url, json={}, follow_redirects=False).status_code == 403, (method, path)
    assert seen > 25


def test_live_stream_is_refused(pair):
    _, _, pack, _ = pair
    with pytest.raises(WebSocketDisconnect) as e, pack.websocket_connect("/ws") as ws:
        ws.receive_json()
    assert e.value.code == 1008


def test_only_owner_changes_packing_password(pair):
    _, own, pack, uid = pair
    assert pack.post("/api/password", json={"current": PW, "new": "tim-packing-02"}).status_code == 403
    assert own.patch(f"/api/users/{uid}", json={"password": "tim-packing-02"}).status_code == 200
    assert pack.get("/api/orders").status_code == 401  # login lama ikut keluar
    assert pack.post("/api/login", json={"username": "packing", "password": "tim-packing-02"}).status_code == 200


def test_role_change_applies_at_once(pair):
    _, own, pack, uid = pair
    assert pack.get("/api/sessions").status_code == 403
    assert own.patch(f"/api/users/{uid}", json={"role": "admin"}).status_code == 200
    assert pack.get("/api/sessions").status_code == 200
    assert own.patch(f"/api/users/{uid}", json={"role": "packing"}).status_code == 200
    assert pack.get("/api/sessions").status_code == 403
