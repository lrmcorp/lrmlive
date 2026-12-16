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
    assert c.get("/api/me").json() == {"logged_in": False, "user": None}
    assert c.post("/api/login", json={"password": "salah"}).status_code == 401
    assert c.post("/api/login", json={"password": "rahasia-panjang"}).status_code == 200
    assert c.get("/api/state").json() == {"state": "idle"}
    me = c.get("/api/me").json()
    assert me["logged_in"] and me["user"]["username"] == "admin" and me["user"]["role"] == "pemilik"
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


def test_change_password(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "kunci-sesi")
    app = create_app(Ctx(settings, sm, EventBus(), None))
    a, b = TestClient(app), TestClient(app)
    for c in (a, b):
        assert c.post("/api/login", json={"password": "rahasia-panjang"}).status_code == 200
    assert a.post("/api/password", json={"current": "salah", "new": "password-baru-123"}).status_code == 400
    assert a.post("/api/password", json={"current": "rahasia-panjang", "new": "pendek"}).status_code == 400
    assert a.post("/api/password", json={"current": "rahasia-panjang", "new": "password-baru-123"}).status_code == 200
    assert a.get("/api/state").status_code == 200  # sesi yang mengganti tetap login
    assert b.get("/api/state").status_code == 401  # sesi lain keluar
    assert b.post("/api/login", json={"password": "rahasia-panjang"}).status_code == 401
    assert b.post("/api/login", json={"username": "admin", "password": "password-baru-123"}).status_code == 200
    # Bertahan setelah restart: password tersimpan di database, bukan di secret awal.
    c = TestClient(create_app(Ctx(settings, sm, EventBus(), None)))
    assert c.post("/api/login", json={"password": "password-baru-123"}).status_code == 200


def test_old_password_file_becomes_first_owner(settings, sm, monkeypatch):
    # Server yang sudah mengganti password lewat versi lama: file itu yang dipakai untuk akun pertama.
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("password-awal-xx"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    f = settings.data_dir / "secrets" / "admin_password_hash"
    f.parent.mkdir(parents=True)
    f.write_text(hash_password("diganti-di-dashboard"))
    c = TestClient(create_app(Ctx(settings, sm, EventBus(), None)))
    assert c.post("/api/login", json={"password": "password-awal-xx"}).status_code == 401
    assert c.post("/api/login", json={"password": "diganti-di-dashboard"}).status_code == 200


def test_users_and_roles(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "kunci-sesi")
    app = create_app(Ctx(settings, sm, EventBus(), None))
    own, piket = TestClient(app), TestClient(app)
    assert own.post("/api/login", json={"username": "admin", "password": "rahasia-panjang"}).status_code == 200

    bad = [{"username": "A B", "name": "x", "password": "panjang-sekali"},
           {"username": "rina", "name": "Rina", "password": "pendek"},
           {"username": "rina", "name": "Rina", "role": "raja", "password": "panjang-sekali"}]
    for body in bad:
        assert own.post("/api/users", json=body).status_code == 400
    r = own.post("/api/users", json={"username": "Rina", "name": "Rina Malam", "password": "piket-malam-01"})
    assert r.status_code == 201 and r.json()["username"] == "rina" and r.json()["role"] == "admin"
    rina = r.json()["id"]
    assert own.post("/api/users", json={"username": "rina", "name": "x", "password": "piket-malam-01"}).status_code == 409

    # Login gagal untuk akun yang tidak ada memberi pesan yang sama dengan password salah.
    assert piket.post("/api/login", json={"username": "tidakada", "password": "x"}).json()["detail"] == \
        piket.post("/api/login", json={"username": "rina", "password": "x"}).json()["detail"]
    assert piket.post("/api/login", json={"username": "RINA ", "password": "piket-malam-01"}).status_code == 200
    assert piket.get("/api/state").status_code == 200
    for path in ("/api/users", "/api/audit", "/shopee/connect"):
        assert piket.get(path, follow_redirects=False).status_code == 403
    assert piket.post("/api/users", json={"username": "x2x", "name": "x", "password": "panjang-sekali"}).status_code == 403
    assert piket.patch(f"/api/users/{rina}", json={"role": "pemilik"}).status_code == 403

    # Satu-satunya pemilik tidak bisa diturunkan atau dinonaktifkan.
    assert own.patch("/api/users/1", json={"active": False}).status_code == 400
    assert own.patch("/api/users/1", json={"role": "admin"}).status_code == 400

    # Reset password oleh pemilik dan nonaktifkan: login lama akun itu langsung keluar.
    assert own.patch(f"/api/users/{rina}", json={"password": "reset-oleh-pemilik"}).status_code == 200
    assert piket.get("/api/state").status_code == 401
    assert piket.post("/api/login", json={"username": "rina", "password": "reset-oleh-pemilik"}).status_code == 200
    assert own.patch(f"/api/users/{rina}", json={"active": False}).json()["active"] is False
    assert piket.get("/api/state").status_code == 401
    assert piket.post("/api/login", json={"username": "rina", "password": "reset-oleh-pemilik"}).status_code == 401

    log = own.get("/api/audit").json()
    actions = [(a["username"], a["action"]) for a in log]
    assert ("admin", "tambah akun") in actions and ("rina", "login") in actions
    assert any(a["action"] == "ubah akun" and "dinonaktifkan" in a["detail"] for a in log)
    assert not any("piket-malam" in a["detail"] or "reset-oleh" in a["detail"] for a in log)  # password tidak tercatat


def test_forged_or_old_tokens_rejected(settings, sm, monkeypatch):
    from livehost.dashboard.app import make_user_token
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "kunci-sesi")
    c = TestClient(create_app(Ctx(settings, sm, EventBus(), None)))
    for tok in (make_token("kunci-sesi"), make_user_token("kunci-lain", 1, 1), make_user_token("kunci-sesi", 1, 2),
                make_user_token("kunci-sesi", 1, 1, ttl=-5), "1.1.9999999999.zz", "a.b.c.d"):
        c.cookies.set("lh_session", tok)
        assert c.get("/api/state").status_code == 401, tok
    c.cookies.set("lh_session", make_user_token("kunci-sesi", 1, 1))
    assert c.get("/api/state").status_code == 200
