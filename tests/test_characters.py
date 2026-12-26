"""Karakter bawaan, layar live, dan status kerja AI."""

import asyncio
import io
import shutil
import subprocess
import time
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from livehost.brain.llm import FakeLLM
from livehost.dashboard.app import Ctx, create_app, hash_password
from livehost.db import AvatarBinding, make_sessionmaker
from livehost.main import build
from livehost.media import characters as ch
from livehost.media.compositor import Compositor
from livehost.media.speech import AudioClip, NullAvatar, NullTTS
from livehost.media.stage import RATE, Stage, decode_wav, mouth_track
from livehost.shopee.mock import MockLive
from livehost.show.orchestrator import RuleViolation, choose_avatar


def tone(sec, rate=16000, chans=1, amp=12000):
    x = (np.sin(np.arange(int(sec * rate)) * 2 * np.pi * 330 / rate) * amp).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(chans)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.repeat(x, chans).tobytes())
    return AudioClip(buf.getvalue(), sec)


def make(settings, sm, avatar=None):
    live = MockLive(comment_rate_per_min=0.0001, time_scale=settings.time_scale)
    return build(settings, sm, live, FakeLLM(seed=3), NullTTS(), avatar or Stage(time_scale=settings.time_scale))


@pytest.fixture
def dash(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "k")
    orch, bus = make(settings, sm)
    app = create_app(Ctx(settings, sm, bus, orch))
    c = TestClient(app)
    c.post("/api/login", json={"password": "rahasia-panjang"})
    return app, c, orch


def test_every_character_renders_and_moves():
    assert len(ch.CHARACTERS) == 6 and {c.gender for c in ch.CHARACTERS.values()} == {"perempuan", "laki-laki"}
    for cid in ch.CHARACTERS:
        shut, wide = ch.render(cid, 180, 320, 0), ch.render(cid, 180, 320, 4)
        assert shut.shape == (320, 180, 3) and (shut != wide).any()
    assert ch.render("sari", 180, 320, 0, dx=-2, dy=3).shape == (320, 180, 3)


def test_mouth_follows_sound():
    pcm = np.concatenate([decode_wav(tone(.4).wav), np.zeros(RATE // 2, np.int16)])
    track = mouth_track(pcm)
    assert max(track[:8]) >= 3 and track[-1] == 0
    assert len(decode_wav(tone(1, 44100, 2).wav)) == pytest.approx(RATE, abs=2)


def test_interrupt_closes_mouth_and_drops_sound():
    async def go():
        st = Stage()
        st.audio_wanted = True
        t = asyncio.create_task(st.speak(tone(5)))
        await asyncio.sleep(.1)
        assert st.speaking and any(st.pcm(2000))
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        return st.speaking, any(st.pcm(2000)), st.mouth(time.monotonic())

    assert asyncio.run(go()) == (False, False, 0)


def test_choice_applies_persists_and_changes_style(settings, sm, dash):
    _, c, orch = dash
    assert c.get("/api/characters").json()["selected"] == "sari"
    assert c.post("/api/character", json={"id": "bima"}).status_code == 200
    assert orch.stage.character.id == "bima" and "Namamu Bima" in orch.replies.system and "Sari" not in orch.replies.system
    assert orch.replies.system.index("ATURAN WAJIB") < orch.replies.system.index("Namamu Bima")
    assert make(settings, sm)[0].stage.character.id == "bima"  # setelah restart
    assert c.post("/api/character", json={"id": "tidakada"}).status_code == 404


def test_character_belongs_to_one_shop(sm):
    choose_avatar(sm, "sari", 1)
    choose_avatar(sm, "ayu", 1)  # toko 1 ganti; sari bebas lagi
    choose_avatar(sm, "sari", 2)
    with pytest.raises(RuleViolation):
        choose_avatar(sm, "sari", 1)
    with sm() as s:
        assert {(b.avatar_id, b.shop_id) for b in s.query(AvatarBinding)} == {("ayu", 1), ("sari", 2)}


def test_only_owner_changes_character_and_login_needed(dash):
    app, c, _ = dash
    c.post("/api/users", json={"username": "piket", "name": "Piket", "role": "admin", "password": "password-piket-1"})
    p = TestClient(app)
    for path in ("/api/preview.jpg", "/api/characters", "/api/characters/sari.jpg", "/api/activity"):
        assert p.get(path).status_code == 401, path
    p.post("/api/login", json={"username": "piket", "password": "password-piket-1"})
    assert p.get("/api/preview.jpg").status_code == 200
    assert p.post("/api/character", json={"id": "ayu"}).status_code == 403


def test_preview_shows_ai_label_and_live_frame(dash):
    _, c, orch = dash

    def pixel(r):
        return Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((24, 24))

    r = c.get("/api/preview.jpg")
    red = pixel(r)
    assert r.headers["x-preview"] == "studio" and red[0] > 170 and red[1] < 110
    assert c.get("/api/preview.jpg?character=raka").headers["x-preview"] == "contoh"
    assert c.get("/api/preview.jpg?character=../x").status_code == 404

    class Sending:
        latest = np.full((640, 360, 3), (0, 0, 255), np.uint8)

    orch.compositor = Sending()
    r = c.get("/api/preview.jpg")
    assert r.headers["x-preview"] == "live" and pixel(r)[2] > 240


def test_livetalking_has_no_picker(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    orch, bus = make(settings, sm, NullAvatar())
    c = TestClient(create_app(Ctx(settings, sm, bus, orch)))
    c.post("/api/login", json={"password": "rahasia-panjang"})
    assert c.get("/api/characters").json()["available"] is False
    assert c.post("/api/character", json={"id": "ayu"}).status_code == 409
    assert c.get("/api/preview.jpg").status_code == 404


def test_activity_reports_work(settings, sm):
    settings.time_scale = 0.2

    async def go():
        orch, _ = make(settings, sm)
        assert orch.activity() == {"doing": "off"}
        await orch.start("Uji", cover_image_url="x")
        orch.live.inject("rina", "kak harganya berapa?")
        seen = []
        for _ in range(60):
            seen.append(orch.activity())
            await asyncio.sleep(.05)
        await orch.emergency_stop("selesai")
        return seen, orch.activity()

    seen, after = asyncio.run(go())
    assert after == {"doing": "off"}
    answers = [a["speaking"] for a in seen if a["speaking"] and a["speaking"]["kind"] == "reply"]
    assert answers and answers[0]["asked"] == {"username": "rina", "text": "kak harganya berapa?"}
    assert any(a["product"] for a in seen) and any(a["next"] for a in seen)


def test_old_database_gets_setting_table(tmp_path):
    url = f"sqlite:///{tmp_path}/lama.db"
    sm = make_sessionmaker(url)
    with sm() as s:
        s.execute(__import__("sqlalchemy").text("DROP TABLE app_setting"))
        s.commit()
    from livehost.show.orchestrator import saved_character

    assert saved_character(make_sessionmaker(url)) == "sari"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg tidak terpasang")
def test_character_video_has_picture_and_voice(tmp_path):
    """Siaran karakter: frame berlabel dan suara sungguhan, waktu nyata."""
    st, out, fails = Stage(), tmp_path / "o.flv", []
    comp = Compositor("", 360, 640, 25, "800k", on_failure=fails.append, source=st)
    comp.start(str(out))
    until = time.time() + 20
    while comp.frames_out < 5 and time.time() < until:
        time.sleep(.02)
    t0, f0 = time.monotonic(), comp.frames_out
    asyncio.run(st.speak(tone(2)))
    time.sleep(.5)
    fps = (comp.frames_out - f0) / (time.monotonic() - t0)
    assert comp.latest is not None
    comp.stop()
    assert not fails and comp.latest is None and 20 < fps < 30
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-f", "s16le", "-ac", "1", "-ar", "8000", "-"],
                         capture_output=True, check=True).stdout
    snd = np.abs(np.frombuffer(raw, np.int16).astype(np.int32))
    loud = (snd[: len(snd) // 800 * 800].reshape(-1, 800).max(axis=1) > 3000).sum() / 10  # detik bersuara
    assert loud == pytest.approx(2, abs=.4)
    img = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt",
                          "rgb24", "-"], capture_output=True, check=True).stdout
    r, g, _ = np.frombuffer(img, np.uint8).reshape(640, 360, 3)[24, 30].astype(int)
    assert r > 120 and g < 110
