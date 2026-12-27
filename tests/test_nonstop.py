"""Host tidak pernah berhenti: topik sendiri, naskah disiapkan lebih awal, pertanyaan disambung tanpa memotong kalimat."""
import asyncio
import json

from sqlalchemy import select

from livehost.brain.llm import FakeLLM
from livehost.brain.replies import ReplyEngine
from livehost.brain.topics import ASKING, TELLING, filler
from livehost.brain.triage import triage
from livehost.brain.validator import validate
from livehost.db import Utterance
from livehost.main import build
from livehost.media.speech import NullAvatar, NullTTS, Speaker
from livehost.shopee.mock import MockLive


def orch_of(settings, sm, tts=None):
    live = MockLive(comment_rate_per_min=0.0001, time_scale=settings.time_scale)
    return build(settings, sm, live, FakeLLM(seed=3), tts or NullTTS(), NullAvatar(settings.time_scale))[0], live


def test_question_waits_for_the_sentence_and_is_bridged(settings, sm):
    async def go():
        orch, live = orch_of(settings, sm)
        events = orch.bus.subscribe()
        await orch.start("Uji", cover_image_url="x")
        await asyncio.sleep(.3)
        live.inject("rina", "kak harganya berapa?")
        await asyncio.sleep(1.5)
        await orch.emergency_stop("selesai")
        seen = []
        while not events.empty():
            seen.append(events.get_nowait())
        return orch, seen

    orch, seen = asyncio.run(go())
    assert orch.stats["interrupted"] == 0 and not any(e["type"] == "interrupted" for e in seen)
    with sm() as s:
        said = list(s.scalars(select(Utterance).order_by(Utterance.id)))
    i = next(i for i, u in enumerate(said) if u.kind == "reply")
    assert said[i].text.startswith("Oh iya, ini Kak rina tanya") and i > 0
    assert len(said) > i + 1 and any(u.kind == "topic" for u in said)  # lanjut mengobrol sesudah menjawab


def test_talks_while_script_is_written_and_focus_follows_speech(settings, sm):
    async def go():
        orch, live = orch_of(settings, sm)
        await orch.start("Uji", cover_image_url="x")
        first, real, gate = orch.focus_item_id, orch.script.segment, asyncio.Event()

        async def slow(*a, **k):
            await gate.wait()
            return await real(*a, **k)

        orch.script.segment = slow
        orch.script_lines.clear()
        orch._refill_at = 0
        await asyncio.sleep(1)
        with sm() as s:
            fillers = [u for u in s.scalars(select(Utterance)) if u.text in ASKING + TELLING]
        still, shown = orch.focus_item_id, len(live.shown)
        gate.set()
        await asyncio.sleep(1.5)
        moved = len(live.shown) > shown
        await orch.emergency_stop("selesai")
        return first, still, moved, fillers

    first, still, moved, fillers = asyncio.run(go())
    assert len(fillers) >= 2 and len({u.text for u in fillers}) == len(fillers)
    assert first == still and moved


def test_next_sentence_is_ready_before_the_current_one_ends():
    class Tts(NullTTS):
        made = []

        async def synth(self, text):
            self.made.append(text)
            return await super().synth(text)

    async def go():
        sp, jobs = Speaker(Tts(), NullAvatar(.01)), []
        sp.on_start = lambda: jobs.append(asyncio.create_task(sp.prepare("Kalimat kedua.")))
        await sp.say("Kalimat pertama.")
        await jobs[0]
        sp.on_start = None
        await sp.say("Kalimat kedua.")
        return sp

    sp = asyncio.run(go())
    assert len(Tts.made) == 2 and not sp._ready  # tidak dibuat (dan dibayar) dua kali


def test_fillers_are_safe(kb):
    pack = kb.facts_for_product(-1)
    for t in ASKING + TELLING:
        assert validate(t, pack).ok and triage(t).category not in ("spam", "abuse") and "shopee" not in t.lower(), t
    assert not any("komentar" in t.lower() or "?" in t for t in TELLING)
    assert filler(lambda t: t not in ASKING, asking=False) is None and filler(lambda t: True, True) is None


def test_model_is_told_which_openings_were_used(kb):
    class Llm:
        seen = []

        async def json(self, system, user, schema, **k):
            self.seen.append(json.loads(user)["recent_openings"])
            return {"reply": "Oh iya, ini ada Kak Rina tanya harga. Nah, Hitam M Rp59.000 ya", "used_fact_ids": [],
                    "needs_admin": False, "admin_note": ""}

    eng = ReplyEngine(Llm(), kb)
    for _ in range(2):
        asyncio.run(eng.answer("Rina", "harga hitam M?", 1001))
    assert Llm.seen == [[], ["Oh iya, ini ada Kak Rina tanya harga."]]


def test_habis_ini_is_not_sold_out(kb):
    pack = kb.facts_for_product(-1)
    assert validate("Nah, habis ini aku lanjut ke model lain ya.", pack).ok and validate("Habis itu kita ngobrol lagi.", pack).ok
    assert not validate("Kak, warna hitam habis ini ya.", pack).ok
