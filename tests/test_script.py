import asyncio

from livehost.brain.llm import FakeLLM
from livehost.brain.script import RepetitionGuard, ScriptEngine


def test_guard_window():
    t = [0.0]
    g = RepetitionGuard(window_sec=100, clock=lambda: t[0])
    g.add("yuk langsung checkout sekarang juga kak")
    assert g.is_repeat("yuk langsung checkout sekarang juga kak")
    t[0] = 200
    assert not g.is_repeat("yuk langsung checkout sekarang juga kak")


class RepeatingLLM:
    async def json(self, system, user, schema, effort="low", max_tokens=2000):
        return {"lines": [{"text": "Kaos ini bahannya adem banget kak", "fact_ids": []},
                          {"text": "Harganya cuma Rp9.000 aja", "fact_ids": []}]}


def test_script_drops_repeats_and_invented_numbers(kb):
    guard = RepetitionGuard()
    eng = ScriptEngine(RepeatingLLM(), kb, guard)
    lines = asyncio.run(eng.segment(1001))
    assert [ln.text for ln in lines] == ["Kaos ini bahannya adem banget kak"]  # Rp9.000 dibuang validator
    guard.add(lines[0].text)
    assert asyncio.run(eng.segment(1001)) == []  # berulang -> dibuang


def test_fake_script_skips_sold_out(kb):
    eng = ScriptEngine(FakeLLM(seed=1), kb, RepetitionGuard())
    texts = " ".join(ln.text for ln in asyncio.run(eng.segment(1001)))
    assert "Putih L" not in texts
