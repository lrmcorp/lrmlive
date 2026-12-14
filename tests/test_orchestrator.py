import asyncio

from sqlalchemy import select

from livehost.brain.llm import FakeLLM
from livehost.db import Comment, LiveSession, Utterance
from livehost.main import build
from livehost.media.speech import NullAvatar, NullTTS
from livehost.shopee.mock import MockLive


def test_end_to_end(settings, sm):
    async def scenario():
        live = MockLive(comment_rate_per_min=0.0001, time_scale=settings.time_scale)
        orch, bus = build(settings, sm, live, FakeLLM(seed=3), NullTTS(), NullAvatar(settings.time_scale))
        await orch.start("Uji", cover_image_url="x")
        assert live.sessions[orch.shopee_session_id]["is_test"] is True  # aturan 6
        live.inject("rina_21", "kak harganya berapa?")
        live.inject("joko", "bisa buat nyembuhin asam urat?")
        live.inject("lia", "halo kak")
        live.inject("tono", "wkwk lucu kakaknya")
        await asyncio.sleep(1.5)
        orch.say_manual("Halo semua, ini pesan dari admin.")
        await asyncio.sleep(1.0)
        await orch.emergency_stop("uji selesai")
        return orch, live

    orch, live = asyncio.run(scenario())
    with sm() as s:
        comments = {c.username: c for c in s.scalars(select(Comment))}
        utts = [u for u in s.scalars(select(Utterance).order_by(Utterance.id))]
        sess = s.scalars(select(LiveSession)).one()
    assert comments["rina_21"].status == "answered" and "rina" in comments["rina_21"].reply_text.lower()
    assert comments["rina_21"].latency_ms is not None
    assert comments["joko"].status == "escalated"
    assert comments["tono"].status == "seen"  # obrolan tidak masuk antrean admin sebagai "terlewat"
    assert any(u.kind == "greet" and "lia" in u.text for u in utts), [(u.kind, u.text[:50]) for u in utts]
    assert any(u.kind == "manual" for u in utts)
    assert any(u.kind == "script" for u in utts)
    assert live.sessions[orch.shopee_session_id]["status"] == 2 and sess.end_reason == "uji selesai"
    assert live.shown  # produk disorot di Shopee
