import asyncio

from livehost.brain.llm import LLMError
from livehost.brain.replies import ReplyEngine


class StubLLM:
    def __init__(self, out):
        self.out = out

    async def json(self, system, user, schema, effort="low", max_tokens=2000):
        if isinstance(self.out, Exception):
            raise self.out
        return self.out


def test_valid_reply_and_name_added(kb):
    eng = ReplyEngine(StubLLM({"reply": "Hitam M harganya Rp59.000 ya", "used_fact_ids": ["price:10011", "x"],
                               "needs_admin": False, "admin_note": ""}), kb)
    r = asyncio.run(eng.answer("rina", "harga hitam M?", 1001))
    assert not r.escalated and r.text.startswith("Oh iya, ini Kak rina tanya") and r.fact_ids == ["price:10011"]


def test_hallucinated_price_escalated(kb):
    eng = ReplyEngine(StubLLM({"reply": "Kak rina, cuma Rp39.000", "used_fact_ids": [], "needs_admin": False,
                               "admin_note": ""}), kb)
    r = asyncio.run(eng.answer("rina", "harga?", 1001))
    assert r.escalated and "admin" in r.text and r.rejected_draft


def test_needs_admin_and_llm_error(kb):
    eng = ReplyEngine(StubLLM({"reply": "", "used_fact_ids": [], "needs_admin": True, "admin_note": "medis"}), kb)
    assert asyncio.run(eng.answer("joko", "bisa obat?", 1001)).admin_note == "medis"
    eng = ReplyEngine(StubLLM(LLMError("timeout")), kb)
    assert asyncio.run(eng.answer("joko", "harga?", 1001)).escalated
