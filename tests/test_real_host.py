"""Host realistis: adapter LiveTalking, pengatur host di mesin GPU, dan pemilihannya di dashboard."""

import asyncio
import importlib.util
import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from livehost.brain.llm import FakeLLM
from livehost.dashboard.app import Ctx, create_app, hash_password
from livehost.main import build
from livehost.media.speech import AudioClip, AvatarError, LiveTalkingAvatar, NullTTS
from livehost.shopee.mock import MockLive
from livehost.show.orchestrator import RuleViolation

HOSTS = [{"id": "rani", "name": "Rani", "gender": "perempuan", "origin": "Jakarta", "look": "Blazer krem"},
         {"id": "dimas", "name": "Dimas", "gender": "laki-laki", "origin": "Surabaya", "look": ""}]


class FakeLT:
    """Meniru jawaban LiveTalking asli: HTTP 200 juga saat gagal, kunci sesi berupa teks."""

    def __init__(self):
        self.active, self.calls, self.up = "dimas", [], True

    def __call__(self, req):
        if not self.up:
            raise httpx.ConnectError("mati")
        p = req.url.path
        self.calls.append(p)
        if p == "/hosts":
            return httpx.Response(200, json={"active": self.active, "hosts": HOSTS})
        if p == "/active":
            self.active = json.loads(req.content)["id"]
            return httpx.Response(200, json={"ok": True})
        if p.endswith(".jpg"):
            return httpx.Response(200, content=b"\xff\xd8foto") if "rani" in p else httpx.Response(404)
        ok = b'name="sessionid"\r\n\r\n0\r\n' in req.content if p == "/humanaudio" else \
            json.loads(req.content).get("sessionid") == "0"
        return httpx.Response(200, json={"code": 0, "msg": "ok"} if ok else {"code": -1, "msg": "session not found"})


@pytest.fixture
def lt():
    return FakeLT()


def make(settings, sm, lt):
    av = LiveTalkingAvatar("http://lt", 0, "http://ctl", transport=httpx.MockTransport(lt))
    return build(settings, sm, MockLive(comment_rate_per_min=.001, time_scale=settings.time_scale), FakeLLM(seed=1),
                 NullTTS(), av)


def test_adapter_matches_livetalking(lt):
    async def go():
        ok = LiveTalkingAvatar("http://lt", 0, transport=httpx.MockTransport(lt))
        await ok.speak(AudioClip(b"RIFF", 0))
        await ok.interrupt()
        assert await ok.health() and lt.calls == ["/humanaudio", "/interrupt_talk", "/is_speaking"]
        lost = LiveTalkingAvatar("http://lt", 7, transport=httpx.MockTransport(lt))
        with pytest.raises(AvatarError):  # dulu dianggap sudah diucapkan
            await lost.speak(AudioClip(b"RIFF", 0))
        assert not await lost.health()

    asyncio.run(go())


def test_pick_in_dashboard(settings, sm, lt, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    orch, bus = make(settings, sm, lt)
    c = TestClient(create_app(Ctx(settings, sm, bus, orch)))
    c.post("/api/login", json={"password": "rahasia-panjang"})
    r = c.get("/api/characters").json()
    assert r["kind"] == "nyata" and r["selected"] is None and [i["name"] for i in r["items"]] == ["Rani", "Dimas"]
    assert c.get("/api/characters/rani.jpg").content == b"\xff\xd8foto"
    assert c.get("/api/characters/..%2Fx.jpg").status_code == 404
    assert c.post("/api/character", json={"id": "tidakada"}).status_code == 404
    assert c.post("/api/character", json={"id": "rani"}).status_code == 200
    assert lt.active == "rani" and "Namamu Rani" in orch.replies.system
    assert c.get("/api/preview.jpg").headers["x-preview"] == "foto"
    assert make(settings, sm, lt)[0].host["id"] == "rani"  # setelah restart
    orch.running = True
    assert c.post("/api/character", json={"id": "dimas"}).status_code == 409
    orch.running = False
    lt.up = False
    r = c.get("/api/characters").json()
    assert not r["available"] and "GPU" in r["error"]
    assert c.post("/api/character", json={"id": "dimas"}).status_code == 502
    assert orch.host["id"] == "rani"


def test_live_needs_a_host_and_the_right_face(settings, sm, lt):
    async def go():
        orch, _ = make(settings, sm, lt)
        with pytest.raises(RuleViolation):
            await orch.start("Uji", cover_image_url="x")
        assert not orch.shopee_session_id
        await orch.set_host("rani")
        lt.active = "dimas"  # mesin GPU dinyalakan ulang dengan wajah lain
        await orch.start("Uji", cover_image_url="x")
        assert lt.active == "rani"
        with pytest.raises(RuleViolation):
            await orch.set_host("dimas")
        await orch.emergency_stop("selesai")
        await orch.set_host("dimas")

    asyncio.run(go())


def test_host_server_switches_process(tmp_path):
    spec = importlib.util.spec_from_file_location("host_server", Path(__file__).parents[1] / "deploy/livetalking/host_server.py")
    hs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hs)
    hs.ROOT = tmp_path
    for h in HOSTS:
        d = tmp_path / h["id"]
        d.mkdir()
        (d / "host.json").write_text(json.dumps(h))
        (d / "photo.jpg").write_bytes(b"foto-" + h["id"].encode())
    (tmp_path / "setengah").mkdir()  # belum selesai dibuat: tidak boleh muncul
    run = hs.Runner([sys.executable, "-c", "import sys,time; open(sys.argv[1] + '.jalan', 'w').close(); time.sleep(60)"])
    run.command[-1] = run.command[-1].replace("sys.argv[1]", f"{str(tmp_path)!r} + '/' + sys.argv[1]")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), hs.handler(run))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    try:
        assert httpx.get(url + "/hosts").json() == {"active": None, "hosts": sorted(HOSTS, key=lambda h: h["id"])}
        assert httpx.get(url + "/hosts/rani.jpg").content == b"foto-rani"
        assert httpx.get(url + "/hosts/..%2Frani.jpg").status_code == 404
        for bad in ({"id": "setengah"}, {"id": "../rani"}, {"id": ["x"]}):
            assert httpx.post(url + "/active", json=bad).status_code == 404
        assert httpx.post(url + "/active", content=b"x").status_code == 400
        assert httpx.post(url + "/active", json={"id": "rani"}).status_code == 200
        first = run.proc
        httpx.post(url + "/active", json={"id": "rani"})
        assert run.proc is first  # tidak dinyalakan ulang percuma
        httpx.post(url + "/active", json={"id": "dimas"})
        assert first.poll() is not None and httpx.get(url + "/hosts").json()["active"] == "dimas"
        until = time.time() + 10
        while not (tmp_path / "dimas.jalan").exists() and time.time() < until:
            time.sleep(.05)
        assert (tmp_path / "dimas.jalan").exists()
    finally:
        run._stop()
        srv.shutdown()
