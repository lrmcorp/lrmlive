"""Host AI membaca chat, menjawab, dan bereaksi di live TikTok."""

import asyncio

import numpy as np
import pytest
from sqlalchemy import select

from livehost.brain.llm import FakeLLM
from livehost.brain.replies import REACTIONS
from livehost.brain.triage import mood, triage
from livehost.db import Comment, HostShop, LiveSession, Utterance
from livehost.main import build, main
from livehost.media import characters as ch
from livehost.media.speech import NullTTS
from livehost.media.acting import GESTURES, Actor
from livehost.media.rig import Pose
from livehost.media.stage import Stage
from livehost.tiktok.live import TikTokLive


def rehearse(settings, sm, chats, shop_id=0, seconds=1.5):
    async def go():
        live = TikTokLive(shop_id)
        stage = Stage(time_scale=settings.time_scale)
        seen, react = [], stage.react
        stage.react = lambda k: (seen.append(k), react(k))
        orch, _ = build(settings, sm, live, FakeLLM(seed=1), NullTTS(), stage)
        await orch.start("Latihan", cover_image_url="-")
        for name, text in chats:
            live.inject(name, text)
            await asyncio.sleep(seconds)
        await orch.emergency_stop("selesai")
        return orch, seen

    return asyncio.run(go())


def test_reads_chat_answers_and_moves(settings, sm):
    settings.reaction_min_gap_sec = 0
    orch, seen = rehearse(settings, sm, [("rina_21", "kak harganya berapa?"), ("tono", "wkwkwk"),
                                         ("joko", "bisa buat nyembuhin asam urat?")])
    with sm() as s:
        by = {c.username: c for c in s.scalars(select(Comment))}
        said = list(s.scalars(select(Utterance)))
        assert s.scalars(select(LiveSession)).one().is_test  # tanpa izin TikTok selalu latihan
        assert not list(s.scalars(select(HostShop)))  # latihan tanpa toko tidak mengunci host
    assert by["rina_21"].status == "answered" and by["joko"].status == "escalated"
    assert any(u.kind == "react" and "tono" in u.text for u in said)
    assert seen[0] == "notice" and "nod" in seen and "laugh" in seen


def test_reactions_are_rate_limited(settings, sm):
    settings.reaction_min_gap_sec = 10_000
    rehearse(settings, sm, [(n, "wkwkwk") for n in ("ani", "budi", "cici")], seconds=.4)
    with sm() as s:
        assert sum(u.kind == "react" for u in s.scalars(select(Utterance))) == 1


def test_own_shop_id_even_when_shopee_shop_is_set(settings, sm):
    orch, _ = rehearse(settings, sm, [], shop_id=7495)
    assert orch.shop_id == 7495


@pytest.mark.parametrize("text,want", [
    ("wkwkwk", "laugh"), ("kakaknya cantik banget", "love"), ("makasih kak", "thanks"), ("aku udah checkout ya", "buy"),
    ("barangnya jelek wkwk", None), ("udah pesan tapi lama", None), ("ga suka", None), ("hmm", None)])
def test_mood(text, want):
    assert mood(text) == want


def test_reaction_lines_make_no_product_claims():
    for line in sum(REACTIONS.values(), []):
        text = line.format(n="rina")
        assert not any(c.isdigit() for c in text) and triage(text).category in ("other", "question")


@pytest.mark.parametrize("kind", GESTURES)
def test_gesture_moves_the_body_and_ends_smoothly(kind):
    def path(moves):
        a = Actor(seed=2)
        return np.array([[p.yaw, p.pitch, p.roll, p.near * 10, p.smile * 10, p.hands[0] * 50] for p in (a.pose(i / 25, None, 0, moves) for i in range(150))])

    plain, react = path(()), path([(kind, 1.)])
    assert (plain[:25] == react[:25]).all() and np.abs(react - plain).max() > 1.5
    assert np.abs(np.diff(react, axis=0)).max() < 2.2  # tidak ada lompatan antar frame


def test_leaning_in_changes_picture_but_not_the_table():
    still, near = (ch.scene(["michelle"], 360, 640, [Pose(near=n)]).astype(int) for n in (0, 1))
    ty = round(ch._place(["michelle"], 360, 640, False)[0]) + 8
    assert np.abs(still[:ty] - near[:ty]).mean() > 2 and np.abs(still[ty:] - near[ty:]).max() <= 6


def test_busy_chat_does_not_pile_up_gestures():
    st = Stage()
    for k in ("notice", "notice", "laugh", "happy", "nod"):
        st.react(k)
    assert [m[0] for m in st._moves] == ["notice", "laugh"]


def test_broadcast_refused_without_connected_shop(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/x.db")
    monkeypatch.setenv("TIKTOK_AI_LIVE_APPROVAL_REF", "TT-1")
    monkeypatch.delenv("TOKEN_ENC_KEY", raising=False)
    with pytest.raises(SystemExit, match="Hubungkan toko TikTok"):
        main(["run", "--platform", "tiktok", "--title", "x"])


def test_one_way_mode_records_chat_but_never_answers(settings, sm):
    settings.reaction_min_gap_sec = 0

    async def go():
        live, stage = TikTokLive(0), Stage(time_scale=settings.time_scale)
        orch, _ = build(settings, sm, live, FakeLLM(seed=1), NullTTS(), stage)
        orch.set_chat_reply(False)
        assert "MODE SATU ARAH" in orch.script.system
        await orch.start("Latihan", cover_image_url="-")
        for name, text in (("rina", "harganya berapa?"), ("tono", "wkwkwk"), ("lia", "halo kak")):
            live.inject(name, text)
        await asyncio.sleep(1.5)
        assert not stage._moves
        orch.set_chat_reply(True)  # diganti di tengah live: pertanyaan yang sama sekarang dijawab
        live.inject("sari", "harganya berapa?")
        await asyncio.sleep(1.5)
        await orch.emergency_stop("selesai")

    asyncio.run(go())
    with sm() as s:
        by = {c.username: c.status for c in s.scalars(select(Comment))}
        said = [u for u in s.scalars(select(Utterance)) if u.kind in ("reply", "react", "greet", "escalate")]
        assert any(u.kind == "script" for u in s.scalars(select(Utterance)))
    assert by == {"rina": "seen", "tono": "seen", "lia": "seen", "sari": "answered"}
    assert said and all("sari" in u.text.lower() for u in said)
    assert "MODE SATU ARAH" not in build(settings, sm, TikTokLive(0), FakeLLM(), NullTTS(), Stage())[0].script.system


def test_switching_to_one_way_drops_answers_already_waiting(settings, sm):
    from livehost.show.orchestrator import PRIO_REPLY, Spoken

    async def go():
        orch, _ = build(settings, sm, TikTokLive(0), FakeLLM(), NullTTS(), Stage())
        orch.queue.put_nowait(Spoken(PRIO_REPLY, 1, "reply", "Kak Rina, ada ya."))
        orch._greet_names = ["rina"]
        orch.set_chat_reply(False)
        sp = await orch._next_utterance()
        if orch._refill:
            orch._refill.cancel()
        assert sp is None or sp.kind not in ("reply", "greet")

    asyncio.run(go())


def test_dashboard_chat_and_mode(settings, sm, monkeypatch):
    from fastapi.testclient import TestClient

    from livehost.dashboard.app import Ctx, create_app, hash_password

    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "k")
    live = TikTokLive(0)
    orch, bus = build(settings, sm, live, FakeLLM(), NullTTS(), Stage())
    app = create_app(Ctx(settings, sm, bus, orch))
    assert TestClient(app).post("/api/chat-mode", json={"reply": False}).status_code == 401
    assert TestClient(app).post("/api/chat", json={"text": "x"}).status_code == 401
    c = TestClient(app)
    c.post("/api/login", json={"password": "rahasia-panjang"})
    assert c.get("/api/state").json() == {"state": "idle", "chat_reply": True}
    assert c.post("/api/chat", json={"text": "halo"}).status_code == 409  # live belum jalan
    assert c.post("/api/chat-mode", json={"reply": False}).status_code == 200 and orch.chat_reply is False
    orch.running, orch.session_id = True, 1
    assert c.post("/api/chat", json={"username": "@rina", "text": " "}).status_code == 400
    assert c.post("/api/chat", json={"username": "@rina", "text": "harga?"}).status_code == 200
    assert live._buffer[0]["username"] == "rina"
    st = c.get("/api/state").json()
    assert st["platform"] == "tiktok" and st["chat_input"] and st["is_test"] and st["chat_reply"] is False
    orch.running = False


def test_shopee_policies_are_not_quoted_on_tiktok(settings, sm):
    orch, _ = rehearse(settings, sm, [("dewi", "ongkir ke surabaya berapa kak")])
    with sm() as s:
        assert s.scalars(select(Comment)).one().status == "escalated"
        assert not any("shopee" in u.text.lower() for u in s.scalars(select(Utterance)))
    assert "LIVE INI DI TIKTOK" in orch.replies.system
