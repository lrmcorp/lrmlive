"""Karakter bawaan, layar live, dan status kerja AI."""

import asyncio
import io
import json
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
from livehost.db import DemoStep, HostShop, Product, make_sessionmaker
from livehost.main import build
from livehost.media import characters as ch
from livehost.media.compositor import Compositor
from livehost.media.speech import AudioClip, NullAvatar, NullTTS, repitch, wav_duration
from livehost.media.stage import RATE, Stage, decode_wav, mouth_track, pose
from livehost.shopee.mock import MockLive
from livehost.show.orchestrator import CastPlan, RuleViolation, claim_hosts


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


def test_eight_women_fully_described_and_moving():
    assert len(ch.CHARACTERS) == 8 and {c.gender for c in ch.CHARACTERS.values()} == {"perempuan"}
    assert {c.group for c in ch.CHARACTERS.values()} == {"Chindo", "Non-Chindo"}
    for cid, c in ch.CHARACTERS.items():
        assert all((c.look, c.face, c.hair, c.outfit, c.personality, c.speech)) and len(c.phrases) >= 3, cid
        shut, wide, blink = (ch.scene([cid], 180, 320, [m]) for m in ((0, 0, 0, 0), (4, 0, 0, 0), (0, 2, 0, 0)))
        assert shut.shape == (320, 180, 3) and (shut != wide).any() and (shut != blink).any(), cid
    assert ch.scene(["vania"], 180, 320, [(0, 0, -2, 3)]).shape == (320, 180, 3)


def test_two_hosts_side_by_side_only_speaker_moves():
    st = Stage(["vania", "laras"])
    w, h = 180, 320
    quiet = ch.scene(st.cast, w, h)
    talk = ch.scene(st.cast, w, h, [(0, 0, 0, 0), (4, 0, 0, 0)])
    diff = (quiet != talk).any(axis=(0, 2))
    assert diff[w // 2:].any() and not diff[: w // 2].any()  # hanya host kanan
    panel = np.full((*ch.panel_size(w, h)[::-1], 3), (0, 0, 255), np.uint8)
    assert (ch.scene(st.cast, w, h, panel=panel)[int(h * .55), w // 2] == (0, 0, 255)).all()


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


def cast(c, **kw):
    return c.post("/api/cast", json={"auto": False, "size": 1, "ids": [], "studio": ch.DEFAULT_STUDIO, **kw})


def test_choice_applies_persists_and_changes_style(settings, sm, dash):
    _, c, orch = dash
    assert c.get("/api/characters").json()["selected"] == ["vania"]
    assert cast(c, ids=["nadia"]).status_code == 200
    for prompt in (orch.replies.system, orch.script.system):
        nadia = ch.CHARACTERS["nadia"]
        assert all(x in prompt for x in ("Namamu Nadia", nadia.look, nadia.hair, nadia.outfit, nadia.speech, *nadia.phrases))
        assert "Vania" not in prompt and prompt.index("ATURAN WAJIB") < prompt.index("Namamu Nadia")
    assert make(settings, sm)[0].cast == ["nadia"]  # setelah restart
    other = list(ch.STUDIOS)[-1]
    assert cast(c, size=2, ids=["yola", "felicia"], studio=other).status_code == 200
    again = make(settings, sm)[0]
    assert again.cast == ["yola", "felicia"] and again.stage.studio == other and "Yola dan Felicia" in again.script.system
    assert cast(c, ids=["tidakada"]).status_code == 404 and cast(c, size=2, ids=["yola", "yola"]).status_code == 404
    assert cast(c, size=2, ids=["yola"]).status_code == 422 and cast(c, ids=["yola"], studio="x").status_code == 404


def test_each_live_gets_different_hosts(settings, sm):
    seen = []

    async def one():
        orch, _ = make(settings, sm)
        upcoming = list(orch.cast)
        await orch.start("Uji", cover_image_url="x")
        assert orch.cast == upcoming  # yang ditampilkan di Pengaturan adalah yang benar-benar live
        await orch.emergency_stop("selesai")
        return orch.cast

    for _ in range(9):
        seen += asyncio.run(one())
    # Empat host bergantian per toko; empat lainnya disisakan untuk live di platform satunya.
    assert len(set(seen)) == 4 and all(seen[i] == seen[i + 4] != seen[i + 1] for i in range(5))
    orch, _ = make(settings, sm)
    orch.set_cast(CastPlan(auto=True, size=2))
    pair = asyncio.run(one())
    assert len(pair) == 2 and not set(pair) & {seen[-1]}
    assert not set(pair) & set(asyncio.run(one()))


def test_duo_takes_turns_with_own_voice(settings, sm):
    settings.time_scale = 0.05

    async def go():
        orch, _ = make(settings, sm)
        orch.set_cast(CastPlan(auto=False, size=2, ids=["jessica", "nadia"]))
        said, real = [], orch.speaker.say

        async def say(text, who=None):
            said.append(who)
            return await real(text, who)

        orch.speaker.say = say
        await orch.start("Uji", cover_image_url="x")
        for _ in range(100):
            await asyncio.sleep(.05)
            if len(said) >= 4:
                break
        await orch.emergency_stop("selesai")
        return said, orch.speaker.voices

    said, voices = asyncio.run(go())
    assert said[:4] == ["jessica", "nadia"] * 2 and voices["jessica"][1] != voices["nadia"][1]
    high = repitch(tone(1), 1.06)
    assert wav_duration(high.wav) == pytest.approx(1 / 1.06, abs=.01) and high.duration == pytest.approx(1 / 1.06)


def test_host_belongs_to_one_shop(sm):
    claim_hosts(sm, ["vania", "laras"], 1)
    claim_hosts(sm, ["vania"], 1)
    claim_hosts(sm, ["yola"], 2)
    with pytest.raises(RuleViolation):
        claim_hosts(sm, ["yola"], 1)
    assert "yola" not in CastPlan(size=2).pick(sm, 1) and CastPlan().pick(sm, 2)[0] not in ("vania", "laras")
    with sm() as s:
        assert {(b.host_id, b.shop_id) for b in s.query(HostShop)} == {("vania", 1), ("laras", 1), ("yola", 2)}


def png(color=(0, 0, 255), size=(400, 300)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


def test_demo_upload_checks_and_preview(settings, sm, dash):
    app, c, _ = dash
    with sm() as s:
        s.add(Product(item_id=77, name="Kuku press-on", active=True))
        s.commit()

    def add(name="a.png", data=png(), item=77, text="Oleskan lem tipis di kuku."):
        return c.post("/api/demos", data={"item_id": item, "text": text}, files={"file": (name, data)})

    assert add().status_code == 200
    assert add(name="a.svg").status_code == 422 and add(data=b"bukan gambar").status_code == 422
    assert add(item=5).status_code == 404 and add(text="x").status_code == 422
    assert len(list((settings.data_dir / "demo").iterdir())) == 1  # berkas yang ditolak tidak tertinggal
    r = c.get("/api/demos").json()
    assert "Kuku press-on" in [p["name"] for p in r["products"]] and r["steps"][0]["video"] is False
    did = r["steps"][0]["id"]
    px = Image.open(io.BytesIO(c.get(f"/api/demos/{did}.jpg").content)).getpixel((180, 350))
    assert px[2] > 200 and px[0] < 60
    p = TestClient(app)
    assert p.get("/api/demos").status_code == 401 and p.get(f"/api/demos/{did}.jpg").status_code == 401
    c.post("/api/users", json={"username": "piket", "name": "Piket", "role": "admin", "password": "password-piket-1"})
    p.post("/api/login", json={"username": "piket", "password": "password-piket-1"})
    assert p.delete(f"/api/demos/{did}").status_code == 403
    assert c.delete(f"/api/demos/{did}").status_code == 200 and not list((settings.data_dir / "demo").iterdir())


def test_demo_picture_shows_while_step_is_explained(settings, sm):
    settings.time_scale = 0.05
    (settings.data_dir / "demo").mkdir(parents=True)
    (settings.data_dir / "demo" / "a.png").write_bytes(png())

    class Comp:
        w, h, latest, on_failure, log = 360, 640, None, None, []

        def show_clip(self, path, sec):
            self.log.append(("show", path.rsplit("/", 1)[-1], orch.activity()["speaking"]["text"]))

        def hide_clip(self):
            self.log.append(("hide",))

        def start(self, url): ...
        def stop(self): ...

    async def go():
        await orch.start("Uji", cover_image_url="x")
        for _ in range(200):
            await asyncio.sleep(.05)
            if ("hide",) in Comp.log:
                break
        await orch.emergency_stop("selesai")

    orch, _ = make(settings, sm)
    orch.compositor = Comp()
    with sm() as s:
        for p in s.query(Product):
            s.add(DemoStep(item_id=p.item_id, text="tekan kuku selama sepuluh detik", media="a.png"))
            s.add(DemoStep(item_id=p.item_id, text="berkas ini hilang", media="hilang.png"))
        s.commit()
    asyncio.run(go())
    shown = next(x for x in Comp.log if x[0] == "show")
    assert shown[1] == "a.png" and "tekan kuku" in shown[2] and ("hide",) in Comp.log
    assert not any("hilang" in str(x) for x in Comp.log)


def test_only_owner_changes_character_and_login_needed(dash):
    app, c, _ = dash
    c.post("/api/users", json={"username": "piket", "name": "Piket", "role": "admin", "password": "password-piket-1"})
    p = TestClient(app)
    for path in ("/api/preview.jpg", "/api/characters", "/api/characters/vania.jpg", "/api/activity"):
        assert p.get(path).status_code == 401, path
    p.post("/api/login", json={"username": "piket", "password": "password-piket-1"})
    assert p.get("/api/preview.jpg").status_code == 200
    assert cast(p, ids=["laras"]).status_code == 403


def test_preview_shows_ai_label_and_live_frame(dash):
    _, c, orch = dash

    def pixel(r):
        return Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((24, 24))

    r = c.get("/api/preview.jpg")
    red = pixel(r)
    assert r.headers["x-preview"] == "studio" and red[0] > 170 and red[1] < 110
    assert c.get("/api/preview.jpg?cast=jessica,yola").headers["x-preview"] == "contoh"
    assert c.get("/api/preview.jpg?cast=../x").status_code == 404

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
    assert cast(c, ids=["laras"]).status_code == 409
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


def test_old_database_gets_new_tables(tmp_path, settings):
    url = f"sqlite:///{tmp_path}/lama.db"
    sm = make_sessionmaker(url)
    with sm() as s:
        for t in ("app_setting", "host_shop", "demo_step"):
            s.execute(__import__("sqlalchemy").text(f"DROP TABLE {t}"))
        s.commit()
    sm = make_sessionmaker(url)
    assert CastPlan.load(sm).pick(sm, 1) == ["vania"]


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


def test_natural_voice_per_host_with_backup(settings, sm):
    import httpx

    from livehost.media.speech import ElevenLabsTTS

    calls = []

    def reply(req):
        calls.append((req.url.path, json.loads(req.content)["text"], req.headers["xi-api-key"]))
        return httpx.Response(200, content=b"\0\1" * 22050) if len(calls) < 3 else httpx.Response(401, json={"detail": "quota_exceeded"})

    async def go():
        tts = ElevenLabsTTS("k", "eleven_flash_v2_5", "bawaan", NullTTS(), httpx.MockTransport(reply))
        orch, _ = make(settings, sm)
        orch.speaker.tts = tts
        orch.set_cast(CastPlan(auto=False, size=2, ids=["vania", "laras"]))
        assert orch.own_voice("vania")
        for who in ("vania", "laras"):
            await orch.speaker.say("halo kak", who)
        assert (await tts.synth("kredit habis")).duration > 0  # suara cadangan, live tidak bisu
        tts.backup = None
        with pytest.raises(RuntimeError, match="ElevenLabs"):
            await tts.synth("kredit habis")
        await tts.aclose()

    asyncio.run(go())
    assert [c[0].rsplit("/", 1)[-1] for c in calls[:2]] == [ch.CHARACTERS["vania"].voice, ch.CHARACTERS["laras"].voice]
    assert calls[0][2] == "k" and len({c.voice for c in ch.CHARACTERS.values()}) == 8


def test_body_moves_smoothly_and_stays_on_table():
    w, h = 360, 640
    a, b = (ch.scene(["vania"], w, h, [(0, 0, 0, 0, lean, tall)]).astype(int) for lean, tall in ((0, 1), (.02, .995)))
    diff = np.abs(a - b).max(2)
    ty = round(ch.TABLE_Y * h)
    assert diff[:ty // 2].max() > 40 and diff[ty:].max() == 0
    poses = [pose(t / 25, .6) for t in range(500)]
    assert max(abs(p[3] - q[3]) for p, q in zip(poses, poses[1:])) < .004


@pytest.mark.parametrize("cid", list(ch.CHARACTERS))
def test_half_blink_is_a_lowered_lid_not_a_blend(cid):
    """Setengah kedip: bagian atas mata sudah kelopak, bagian bawahnya masih mata terbuka utuh (tidak berbayang)."""
    full, half = (np.asarray(im).astype(int) for im in (ch._photos(cid)[2], ch._half_shut(cid)))
    h, w = half.shape[:2]
    for x in (w // 5, w - w // 5):
        col = half[:, x, 3]
        assert col[: h // 2].max() > 200  # kelopak menutup bagian atas
        assert col[int(h * .72):].max() == 0 and full[int(h * .72), x, 3] > 0  # bawah tidak disentuh
        assert ((col > 40) & (col < 200)).sum() < h * .4  # tepi tegas, bukan campuran
