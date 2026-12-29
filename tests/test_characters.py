"""Karakter bawaan, layar live, dan status kerja AI."""

import asyncio
import io
import json
import shutil
import subprocess
import time
import wave
from dataclasses import replace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from livehost.brain.llm import FakeLLM
from livehost.dashboard.app import Ctx, create_app, hash_password
from livehost.db import DemoStep, HostShop, Product, make_sessionmaker
from livehost.main import build
from livehost.media import characters as ch
from livehost.media import lips, rig
from livehost.media.acting import GESTURES, Actor, Line
from livehost.media.compositor import Compositor
from livehost.media.speech import AudioClip, NullAvatar, NullTTS, repitch, wav_duration
from livehost.media.rig import Pose
from livehost.media.stage import RATE, Stage, decode_wav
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


def test_four_women_fully_described_and_moving():
    assert list(ch.CHARACTERS) == ["michelle", "angela", "wulan", "aisyah"]
    assert {c.gender for c in ch.CHARACTERS.values()} == {"perempuan"}
    assert {c.group for c in ch.CHARACTERS.values()} == {"Chindo", "Non-Chindo"}
    assert len({c.motion for c in ch.CHARACTERS.values()}) == 4  # sifat geraknya berbeda
    for cid, c in ch.CHARACTERS.items():
        assert all((c.look, c.face, c.hair, c.outfit, c.personality, c.speech)) and len(c.phrases) >= 3, cid
        rest = ch.scene([cid], 180, 320)
        assert rest.shape == (320, 180, 3)
        for p in (Pose(open=6), Pose(open=3, wide=-1), Pose(lid=1), Pose(gaze=(1, 0)), Pose(yaw=6), Pose(pitch=5), Pose(roll=4),
                  Pose(lean=2), Pose(near=1), Pose(twist=6), Pose(breath=1), Pose(shrug=(.05, .05)), Pose(hands=(.1, .1)),
                  Pose(brow=1), Pose(smile=1)):
            assert (rest != ch.scene([cid], 180, 320, [p])).any(), (cid, p)


def test_two_hosts_side_by_side_only_speaker_moves():
    st = Stage(["wulan", "aisyah"])
    w, h = 180, 320
    quiet = ch.scene(st.cast, w, h)
    talk = ch.scene(st.cast, w, h, [Pose(), Pose(open=6)])
    diff = (quiet != talk).any(axis=(0, 2))
    assert diff[w // 2:].any() and not diff[: w // 2].any()  # hanya host kanan
    panel = np.full((*ch.panel_size(w, h)[::-1], 3), (0, 0, 255), np.uint8)
    assert (ch.scene(st.cast, w, h, panel=panel)[int(h * .55), w // 2] == (0, 0, 255)).all()


def test_mouth_follows_sound():
    pcm = np.concatenate([decode_wav(tone(.4).wav), np.zeros(RATE // 2, np.int16)])
    track = lips.track(pcm)
    assert len(track) == int(len(pcm) / RATE * 25) and (track[-8:] == 0).all()  # diam: bibir menutup
    assert not lips.track(np.zeros(RATE, np.int16)).any() and len(lips.track(np.zeros(10, np.int16))) == 0
    assert len(decode_wav(tone(1, 44100, 2).wav)) == pytest.approx(RATE, abs=2)


def vowel(f1, f2, sec=.35):
    """Bunyi vokal sederhana: getaran pita suara yang disaring dua resonansi rongga mulut."""
    t = np.arange(int(sec * RATE)) / RATE
    x = sum(np.sin(2 * np.pi * 210 * k * t) * (1 / (1 + ((210 * k - f1) / 90) ** 2) + .5 / (1 + ((210 * k - f2) / 130) ** 2) + .01)
            for k in range(1, 36))
    return x * np.hanning(len(t)) ** .3


def test_lips_change_shape_with_the_vowel():
    sound = np.concatenate([np.concatenate([vowel(*f), np.zeros(RATE // 5)]) for f in ((850, 1500), (330, 2700), (350, 800))])
    pcm = (sound / np.abs(sound).max() * 20000).astype(np.int16)
    a, i, u = (lips.track(pcm)[int(k * .55 * 25) + 2:int(k * .55 * 25) + 8].mean(0) for k in range(3))
    assert a[0] > i[0] and a[0] > u[0]  # a paling terbuka
    assert i[1] > u[1] + .5  # i melebar, u mengerucut


def test_interrupt_closes_mouth_and_drops_sound():
    async def go():
        st = Stage()
        st.audio_wanted = True
        t = asyncio.create_task(st.speak(tone(5)))
        await asyncio.sleep(.1)
        assert st.speaking and any(st.pcm(2000))
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        return st.speaking, any(st.pcm(2000)), st.poses(time.monotonic())[0].open

    assert asyncio.run(go()) == (False, False, 0)


def cast(c, **kw):
    return c.post("/api/cast", json={"auto": False, "size": 1, "ids": [], "studio": ch.DEFAULT_STUDIO, **kw})


def test_choice_applies_persists_and_changes_style(settings, sm, dash):
    _, c, orch = dash
    assert c.get("/api/characters").json()["selected"] == ["michelle"]
    assert cast(c, ids=["wulan"]).status_code == 200
    for prompt in (orch.replies.system, orch.script.system):
        host = ch.CHARACTERS["wulan"]
        assert all(x in prompt for x in ("Namamu Wulan", host.look, host.hair, host.outfit, host.speech, *host.phrases))
        assert "Michelle" not in prompt and prompt.index("ATURAN WAJIB") < prompt.index("Namamu Wulan")
    assert make(settings, sm)[0].cast == ["wulan"]  # setelah restart
    other = list(ch.STUDIOS)[-1]
    assert cast(c, size=2, ids=["aisyah", "angela"], studio=other).status_code == 200
    again = make(settings, sm)[0]
    assert again.cast == ["aisyah", "angela"] and again.stage.studio == other and "Aisyah dan Angela" in again.script.system
    assert cast(c, ids=["tidakada"]).status_code == 404 and cast(c, size=2, ids=["aisyah", "aisyah"]).status_code == 404
    assert cast(c, size=2, ids=["aisyah"]).status_code == 422 and cast(c, ids=["aisyah"], studio="x").status_code == 404


def test_each_live_gets_different_hosts(settings, sm):
    seen = []

    async def one():
        orch, _ = make(settings, sm)
        upcoming = list(orch.cast)
        await orch.start("Uji", cover_image_url="x")
        assert orch.cast == upcoming  # yang ditampilkan di Pengaturan adalah yang benar-benar live
        await orch.emergency_stop("selesai")
        return orch.cast

    for _ in range(5):
        seen += asyncio.run(one())
    # Dua host bergantian per toko; dua lainnya disisakan untuk live di platform satunya.
    assert len(set(seen)) == 2 and all(seen[i] == seen[i + 2] != seen[i + 1] for i in range(3))
    orch, _ = make(settings, sm)
    orch.set_cast(CastPlan(auto=True, size=2))
    assert set(asyncio.run(one())) == set(seen)


def test_duo_takes_turns_with_own_voice(settings, sm):
    settings.time_scale = 0.05

    async def go():
        orch, _ = make(settings, sm)
        orch.set_cast(CastPlan(auto=False, size=2, ids=["michelle", "wulan"]))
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
    assert said[:4] == ["michelle", "wulan"] * 2 and voices["michelle"][1] != voices["wulan"][1]
    high = repitch(tone(1), 1.06)
    assert wav_duration(high.wav) == pytest.approx(1 / 1.06, abs=.01) and high.duration == pytest.approx(1 / 1.06)


def test_host_belongs_to_one_shop(sm):
    claim_hosts(sm, ["michelle", "wulan"], 1)
    claim_hosts(sm, ["michelle"], 1)
    claim_hosts(sm, ["aisyah"], 2)
    with pytest.raises(RuleViolation):
        claim_hosts(sm, ["aisyah"], 1)
    assert "aisyah" not in CastPlan(size=2).pick(sm, 1) and CastPlan().pick(sm, 2)[0] not in ("michelle", "wulan")
    with sm() as s:
        assert {(b.host_id, b.shop_id) for b in s.query(HostShop)} == {("michelle", 1), ("wulan", 1), ("aisyah", 2)}


def test_hosts_that_no_longer_exist_do_not_block_the_shop(sm):
    with sm() as s:
        for old in ("vania", "laras", "yola"):
            s.add(HostShop(host_id=old, shop_id=1))
        s.commit()
    assert CastPlan(size=2).pick(sm, 1) == ["michelle", "angela"]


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
    for path in ("/api/preview.jpg", "/api/characters", "/api/characters/michelle.jpg", "/api/activity"):
        assert p.get(path).status_code == 401, path
    p.post("/api/login", json={"username": "piket", "password": "password-piket-1"})
    assert p.get("/api/preview.jpg").status_code == 200
    assert cast(p, ids=["wulan"]).status_code == 403


def test_preview_shows_ai_label_and_live_frame(dash):
    _, c, orch = dash

    def pixel(r):
        return Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((24, 24))

    r = c.get("/api/preview.jpg")
    red = pixel(r)
    assert r.headers["x-preview"] == "studio" and red[0] > 170 and red[1] < 110
    assert c.get("/api/preview.jpg?cast=michelle,aisyah").headers["x-preview"] == "contoh"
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
    assert cast(c, ids=["wulan"]).status_code == 409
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
    assert CastPlan.load(sm).pick(sm, 1) == ["michelle"]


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


def test_natural_voice_per_host_with_backup(settings, sm, monkeypatch):
    import httpx

    for cid, v in (("michelle", "suara-a"), ("wulan", "suara-b")):
        monkeypatch.setitem(ch.CHARACTERS, cid, replace(ch.CHARACTERS[cid], voice=v))

    from livehost.media.speech import ElevenLabsTTS

    calls = []

    def reply(req):
        calls.append((req.url.path, json.loads(req.content)["text"], req.headers["xi-api-key"]))
        return httpx.Response(200, content=b"\0\1" * 22050) if len(calls) < 3 else httpx.Response(401, json={"detail": "quota_exceeded"})

    async def go():
        tts = ElevenLabsTTS("k", "eleven_flash_v2_5", "bawaan", NullTTS(), httpx.MockTransport(reply))
        orch, _ = make(settings, sm)
        orch.speaker.tts = tts
        orch.set_cast(CastPlan(auto=False, size=2, ids=["michelle", "wulan"]))
        assert orch.own_voice("michelle")
        for who in ("michelle", "wulan"):
            await orch.speaker.say("halo kak", who)
        assert (await tts.synth("kredit habis")).duration > 0  # suara cadangan, live tidak bisu
        tts.backup = None
        with pytest.raises(RuntimeError, match="ElevenLabs"):
            await tts.synth("kredit habis")
        await tts.aclose()

    asyncio.run(go())
    assert [c[0].rsplit("/", 1)[-1] for c in calls[:2]] == ["suara-a", "suara-b"]
    assert calls[0][2] == "k"


def test_body_moves_but_table_studio_and_elbows_stay():
    w, h, rest = 360, 640, ch.scene(["angela"], 360, 640).astype(int)
    moved = ch.scene(["angela"], w, h, [Pose(yaw=6, pitch=3, roll=3, lean=2.5, near=.6, twist=5, breath=1, shrug=(.03, .03))]).astype(int)
    diff = np.abs(rest - moved).max(2)
    table = round(ch._place(["angela"], w, h, False)[0])
    assert diff[:table].max() > 60  # badan bergerak
    assert diff[table + 8:].max() <= 6 and diff[:40, :60].max() == 0  # meja, tangan yang bertumpu, dan studio diam: kamera tidak bergerak


def stretch(r, pose):
    """Luas tiap petak kulit dibanding aslinya: 0 atau kurang berarti terlipat."""
    dx, dy = r.skin(pose)
    x, y = r.x + dx, r.y + dy
    ink = cv2.resize(r.img["cut"][..., 3], (r.nx, r.ny))[:-1, :-1] > 128
    area = np.diff(x, axis=1)[:-1] * np.diff(y, axis=0)[:, :-1] - np.diff(y, axis=1)[:-1] * np.diff(x, axis=0)[:, :-1]
    return area[ink] / rig.CELL ** 2


@pytest.mark.parametrize("cid", list(ch.CHARACTERS))
def test_skin_never_tears(cid):
    """Lengan, leher, dan rambut tetap menyambung, juga di pose terjauh sekalipun."""
    r = rig.load(cid)
    p = Pose(open=6.4, yaw=11, pitch=9, roll=7, lean=3.6, near=1, twist=9, breath=1, shrug=(.08, .08), hands=(.18, .10), reach=.08, brow=1,
             smile=1, hair=(.06, .04))
    for sign in (1, -1):
        q = replace(p, yaw=p.yaw * sign, roll=p.roll * sign, lean=p.lean * sign, twist=p.twist * sign, hair=(p.hair[0] * -sign, p.hair[1]))
        assert 0 < stretch(r, q).min() and stretch(r, q).max() < 2.6
    for seed in range(3):  # gerakan yang benar-benar dipakai saat live, dengan semua reaksi sekaligus
        a, line = Actor(ch.CHARACTERS[cid].motion, seed), Line(1, 14, lips.babble(14, seed), [(.3 + .4 * k, 1) for k in range(32)])
        moves = [(g, 2 + 3 * i) for i, g in enumerate(GESTURES)]
        for t in range(400):
            pose = a.pose(t / 25, line, seed - 1, moves)
            if t % 5 == 0:
                assert stretch(r, pose).min() > .3, pose


def test_actor_is_smooth_alive_and_follows_the_voice():
    line = Line(1, 6, lips.babble(6, 3), [(.4 + .5 * k, .8) for k in range(11)])
    a = Actor(seed=4)
    poses = [a.pose(t / 25, line) for t in range(400)]
    keys = ("yaw", "pitch", "roll", "lean", "near", "twist", "brow", "smile")
    path = np.array([[getattr(p, k) for k in keys] + [*p.hands, *p.shrug] for p in poses])
    step = np.abs(np.diff(path, axis=0)).max(0)
    assert (step < (2, 2.2, 1.5, .5, .2, 1.5, .4, .3, .05, .05, .03, .03)).all()  # tidak ada sentakan antar gambar
    assert path[:, 0].std() > .8 and path[:, 3].std() > .2  # kepala dan badan sama-sama bergerak
    assert sum(p.lid == 1 for p in poses) >= 2 and len({p.gaze for p in poses}) >= 2  # berkedip dan melirik
    talking, silent = path[30:170], path[230:]
    assert np.abs(np.diff(talking[:, 1])).mean() > 1.3 * np.abs(np.diff(silent[:, 1])).mean()  # mengangguk saat bicara
    assert talking[:, 8:10].max() > .03 and all(p.open == 0 for p in poses[180:])
    b = Actor(seed=4)
    b.pose(0)
    assert b.pose(500).yaw == b.pose(500.01).yaw  # jeda lama tidak dikejar


def test_two_listeners_react_and_face_each_other():
    a = Actor(seed=1)
    assert np.mean([a.pose(t / 25, None, 1).yaw for t in range(500)]) > 1.5  # menengok ke rekan di kanan
