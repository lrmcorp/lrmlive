"""Uji regresi untuk pemeriksaan menyeluruh: mesin live, basis pengetahuan, sinkron toko, dan dashboard."""
import asyncio
import json
import time

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from livehost.brain.llm import FakeLLM
from livehost.config import Settings
from livehost.dashboard.app import Ctx, create_app, hash_password
from livehost.db import Comment, LiveSession, Product, Promo, Variant, utcnow
from livehost.kb.sync import load_erp_csv, load_manual
from livehost.main import build
from livehost.market.sync import MarketSync
from livehost.market.vault import DISCONNECTED, EXPIRING, NEEDS_LOGIN, ShopVault
from livehost.media.compositor import Compositor
from livehost.media.speech import NullAvatar, NullTTS
from livehost.reports import session_report
from livehost.shopee.client import ShopeeApp, ShopeeError, verify_push
from livehost.shopee.mock import MockLive
from livehost.shopee.orders import OrderSyncJob
from livehost.textutil import err_text, speakable, spoken_name

TOK = {"access_token": "a", "refresh_token": "r", "expire_at": time.time() + 9999}


@pytest.fixture
def dash(settings, sm, monkeypatch):
    """Dashboard mode siaga: orchestrator ada, live belum dimulai."""
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "k")
    orch, bus = make_orch(settings, sm)
    c = TestClient(create_app(Ctx(settings, sm, bus, orch)))
    c.post("/api/login", json={"password": "rahasia-panjang"})
    return c


def make_orch(settings, sm, live=None):
    live = live or MockLive(comment_rate_per_min=0.0001, time_scale=settings.time_scale)
    return build(settings, sm, live, FakeLLM(seed=3), NullTTS(), NullAvatar(settings.time_scale))


def vault_of(sm):
    return ShopVault(sm, Fernet.generate_key().decode())


# ---- dashboard ----

def test_standby_is_idle_and_controls_refuse(dash):
    assert dash.get("/api/state").json() == {"state": "idle", "chat_reply": True}
    for path, body in (("say", {"text": "x"}), ("pause", None), ("resume", None), ("emergency-stop", {}),
                       ("ban", {"user_id": "1"})):
        assert dash.post(f"/api/{path}", json=body).status_code == 409, path
    assert dash.post("/api/say", json={"text": "x" * 5000}).status_code == 422


def test_websocket_refuses_other_subdomain(dash):
    with pytest.raises(WebSocketDisconnect) as e:
        with dash.websocket_connect("/ws", headers={"origin": "https://lain.hasseedev.com"}) as ws:
            ws.receive_json()
    assert e.value.code == 1008


def test_private_data_not_cached_and_schema_hidden(dash):
    assert dash.get("/api/orders").headers["cache-control"] == "no-store"
    assert dash.get("/openapi.json").status_code == 404
    assert dash.get("/api/orders?date_from=0001-01-01").status_code == 400


def test_simultaneous_password_guesses_are_limited(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    app = create_app(Ctx(settings, sm, make_orch(settings, sm)[1], None))

    async def burst():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as h:
            return await asyncio.gather(*[h.post("/api/login", json={"password": f"w{i}"}) for i in range(30)])

    codes = [r.status_code for r in asyncio.run(burst())]
    assert codes.count(401) <= 6 and codes.count(429) >= 24


# ---- mesin live ----

def test_one_bad_comment_does_not_stop_reading(settings, sm):
    async def go():
        live = MockLive(comment_rate_per_min=0.0001, time_scale=settings.time_scale)
        orch, _ = make_orch(settings, sm, live)
        await orch.start("Uji", cover_image_url="x")
        real = orch._on_comment

        async def flaky(c, key):
            if c["username"] == "rusak":
                raise ValueError("db")
            await real(c, key)

        orch._on_comment = flaky
        live.inject("rusak", "x")
        await asyncio.sleep(0.2)
        live.inject("budi", "halo")
        await asyncio.sleep(0.3)
        await orch.emergency_stop("selesai")
        return orch.stats["comments"]

    assert asyncio.run(go()) == 1


def test_reply_engine_crash_reaches_admin(settings, sm):
    async def go():
        live = MockLive(comment_rate_per_min=0.0001, time_scale=settings.time_scale)
        orch, _ = make_orch(settings, sm, live)

        async def boom(*a):
            raise TypeError("rusak")

        orch.replies.answer = boom
        await orch.start("Uji", cover_image_url="x")
        live.inject("rina", "harganya berapa kak?")
        await asyncio.sleep(0.5)
        await orch.emergency_stop("selesai")

    asyncio.run(go())
    with sm() as s:
        assert s.query(Comment).one().status == "escalated"


def test_slow_script_does_not_delay_admin(settings, sm):
    async def go():
        orch, _ = make_orch(settings, sm)
        orch.running = True

        async def slow(*a):
            await asyncio.sleep(30)

        orch.script.segment = slow
        assert (await asyncio.wait_for(orch._next_utterance(), 1)).kind == "topic"  # tetap mengobrol sambil menunggu
        orch.say_manual("Pesan admin")
        sp = await asyncio.wait_for(orch._next_utterance(), 1)
        orch._refill.cancel()
        return sp.text

    assert asyncio.run(go()) == "Pesan admin"


def test_stop_during_start_ends_shopee_session(settings, sm):
    async def go():
        live = MockLive(comment_rate_per_min=0.0001, time_scale=settings.time_scale)
        orch, _ = make_orch(settings, sm, live)
        real = live.start_session

        async def start(sid, domain):
            await orch.emergency_stop("video gagal")  # stop mendahului start_session
            return await real(sid, domain)

        live.start_session = start
        with pytest.raises(RuntimeError):
            await orch.start("Uji", cover_image_url="x")
        return live.sessions[orch.shopee_session_id]["status"], orch.running

    assert asyncio.run(go()) == (2, False)


def test_missing_ffmpeg_reports_failure():
    c = Compositor("x", 32, 32, 25, "1k")

    def none(*a, **k):
        raise FileNotFoundError("ffmpeg")

    c._decoder = none
    fails = []
    c.on_failure = fails.append
    c.start("rtmp://x")
    c._thread.join(5)
    assert fails and "ffmpeg" in fails[0]


def test_stalled_avatar_stops_live(monkeypatch):
    import subprocess

    import livehost.media.compositor as cm

    monkeypatch.setattr(cm, "START_SEC", 0.3)
    c = Compositor("x", 32, 32, 25, "1k")
    c._decoder = lambda *a, **k: subprocess.Popen(["sleep", "60"], stdout=subprocess.PIPE)
    c._encoder = lambda url: subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    fails = []
    c.on_failure = fails.append
    c.start("rtmp://x")
    c._thread.join(8)
    assert fails and not c._thread.is_alive()


# ---- ucapan ----

@pytest.mark.parametrize("text, spoken", [
    ("Rp1,5jt", "satu koma lima juta rupiah"), ("Rp59rb", "lima puluh sembilan ribu rupiah"),
    ("RP59.000", "lima puluh sembilan ribu rupiah"), ("12,5%", "dua belas koma lima persen")])
def test_prices_are_spoken_correctly(text, spoken):
    assert speakable(text) == spoken


def test_abusive_username_not_spoken():
    assert spoken_name("anjing_lu") == "lu" and spoken_name("goblok") == "kak"


# ---- basis pengetahuan ----

def test_erp_price_with_thousands_dot(sm, tmp_path):
    p = tmp_path / "erp.csv"
    p.write_text("\ufeffitem_id,model_id,name,variant,price,original_price,stock\n7,70,Kaos,L,59.000,79000,3\n", encoding="utf-8")
    load_erp_csv(sm, p)
    with sm() as s:
        assert (s.get(Variant, 70).price, s.get(Variant, 70).original_price) == (59000, 79000)


def test_removed_manual_facts_are_forgotten(sm, tmp_path):
    m = tmp_path / "m.json"
    m.write_text(json.dumps({"promos": [{"id": "z", "name": "n", "detail": "Rp1"}],
                             "products": {"1001": {"claims": ["klaim lama"]}}}))
    load_manual(sm, m)
    m.write_text(json.dumps({"promos": [], "products": {}}))
    load_manual(sm, m)
    with sm() as s:
        assert s.get(Promo, "manual-z") is None and not s.get(Product, 1001).claims


def test_multiword_alias_matches(sm, kb):
    with sm() as s:
        s.get(Product, 1002).aliases = ["bawahan formal"]
        s.commit()
    assert 1002 in kb.facts_for_comment("yang formal ada?", None).item_ids


# ---- toko ----

def test_disconnected_shop_stays_gone_and_expiry_warning_stays(sm):
    v = vault_of(sm)
    v.save_shop("shopee", 5, TOK)
    v.set_status("shopee", 5, DISCONNECTED)
    v.set_status("shopee", 5, NEEDS_LOGIN, "x")
    assert v.get("shopee", 5).status == DISCONNECTED
    v.save_shop("shopee", 6, TOK)
    v.record_sync("shopee", 6, 0, f"{EXPIRING}.")
    v.record_sync("shopee", 6, 0, None)
    assert v.get("shopee", 6).last_error.startswith(EXPIRING)
    v.save_shop("shopee", 6, TOK)  # hubungkan ulang
    v.record_sync("shopee", 6, 0, None)
    assert v.get("shopee", 6).last_error is None


def test_timeout_is_reported_as_failure(sm):
    class Down:
        shop_id = 1

        async def get_order_list(self, *a, **k):
            raise httpx.ReadTimeout("")

    job = OrderSyncJob(sm, Down())
    asyncio.run(job.run_once())
    assert job.last_error and err_text(httpx.ReadTimeout(""))


def test_order_sync_survives_database_hiccup(sm, monkeypatch):
    ms = MarketSync(sm, vault_of(sm))
    ms.interval = 0
    n = []

    async def once():
        n.append(1)
        if len(n) == 1:
            raise RuntimeError("db mati")
        if len(n) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(ms, "run_once", once)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ms.run_forever())
    assert len(n) == 3


def shopee_client(sm, handler):
    v = vault_of(sm)
    v.save_shop("shopee", 555, TOK, expire_at=TOK["expire_at"])
    app = ShopeeApp(1, "k", v)
    app.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return app.client(555)


def test_html_error_page_gives_clear_message(sm):
    c = shopee_client(sm, lambda r: httpx.Response(502, text="<html>Bad gateway"))
    with pytest.raises(ShopeeError) as e:
        asyncio.run(c.call("GET", "/api/v2/shop/get_shop_info"))
    assert e.value.error == "http_502"


def test_rejected_token_is_refreshed_once(sm):
    seen = []

    def handler(r):
        if r.url.path.endswith("access_token/get"):
            return httpx.Response(200, json={"error": "", "access_token": "baru", "refresh_token": "r2", "expire_in": 14400})
        seen.append(r.url.params["access_token"])
        ok = seen[-1] == "baru"
        return httpx.Response(200, json={"error": "" if ok else "invalid_acceess_token", "message": "", "response": {}})

    asyncio.run(shopee_client(sm, handler).call("GET", "/api/v2/shop/get_shop_info"))
    assert seen == ["a", "baru"]


def test_non_ascii_signature_is_rejected_not_crash():
    assert verify_push("k", "u", b"x", "é") is False


# ---- laporan dan konfigurasi ----

def test_manual_metrics_drive_derived_numbers(sm):
    from datetime import timedelta

    with sm() as s:
        end = utcnow()
        rec = LiveSession(shop_id=1, title="m", started_at=end - timedelta(hours=2), ended_at=end,
                          manual_metrics={"gmv": 1000000, "orders": 10, "viewers": 200})
        s.add(rec)
        s.commit()
        sid = rec.id
    r = session_report(sm, sid)["summary"]
    assert r["gmv_per_hour"] == pytest.approx(500000, rel=.01) and r["conversion"] == 0.05


def test_empty_env_uses_default(monkeypatch):
    monkeypatch.setenv("SHOPEE_BASE_URL", "")
    monkeypatch.setenv("PUBLIC_BASE_URL", "")
    s = Settings()
    assert s.shopee_base_url.startswith("https://") and s.public_base_url.startswith("https://")
