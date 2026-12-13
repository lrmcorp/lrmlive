"""Mesin balas komentar (brief komponen 3)."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

from ..kb.store import FactPack, KnowledgeBase
from .llm import LLM, LLMError
from .prompts import REPLY_SCHEMA, reply_system
from .validator import validate

log = logging.getLogger(__name__)


def escalation_line(username: str) -> str:
    return f"Kak {username}, pertanyaannya aku cek ke admin dulu ya, ditunggu sebentar."


@dataclass
class ReplyResult:
    text: str
    fact_ids: list[str] = field(default_factory=list)
    escalated: bool = False
    admin_note: str = ""
    latency_ms: int = 0
    rejected_draft: str | None = None
    item_ids: list[int] = field(default_factory=list)


class ReplyEngine:
    def __init__(self, llm: LLM, kb: KnowledgeBase, style: str = "", effort: str = "low"):
        self.llm, self.kb, self.effort = llm, kb, effort
        self.system = reply_system(style)

    async def answer(self, username: str, comment: str, focus_item_id: int | None) -> ReplyResult:
        t0 = time.monotonic()
        pack: FactPack = self.kb.facts_for_comment(comment, focus_item_id)
        payload = {
            "task": "reply",
            "username": username,
            "comment": comment,
            "focus_item_id": focus_item_id,
            "facts": pack.render(),
        }
        try:
            out = await self.llm.json(self.system, json.dumps(payload, ensure_ascii=False), REPLY_SCHEMA,
                                      effort=self.effort, max_tokens=2000)
        except LLMError as e:
            log.warning("LLM gagal untuk komentar %r: %s", comment, e)
            return self._escalate(username, f"LLM gagal: {e}", t0, pack)

        draft = (out.get("reply") or "").strip()
        if out.get("needs_admin") or not draft:
            return self._escalate(username, out.get("admin_note") or "fakta tidak cukup", t0, pack)

        # Pastikan nama penanya disebut.
        if username.lower() not in draft.lower():
            draft = f"Kak {username}, {draft[0].lower() + draft[1:]}"

        known = pack.by_id()
        used = [i for i in out.get("used_fact_ids", []) if i in known]
        check = validate(draft, pack, comment=f"{comment} {username}")
        if not check.ok:
            log.info("Jawaban ditolak validator: %s | %s", draft, check.reasons)
            res = self._escalate(username, "validator: " + "; ".join(check.reasons), t0, pack)
            res.rejected_draft = draft
            return res
        return ReplyResult(text=draft, fact_ids=used, latency_ms=int((time.monotonic() - t0) * 1000),
                           item_ids=pack.item_ids)

    @staticmethod
    def _escalate(username: str, note: str, t0: float, pack: FactPack) -> ReplyResult:
        return ReplyResult(text=escalation_line(username), escalated=True, admin_note=note,
                           latency_ms=int((time.monotonic() - t0) * 1000), item_ids=pack.item_ids)
