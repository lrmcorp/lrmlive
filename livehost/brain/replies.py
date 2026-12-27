"""Mesin balas komentar (brief komponen 3)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field

from ..kb.store import FactPack, KnowledgeBase
from .llm import LLM, LLMError
from .prompts import REPLY_SCHEMA, reply_system
from .triage import triage
from ..textutil import spoken_name
from .validator import validate

log = logging.getLogger(__name__)

MAX_REPLY_CHARS = 500  # prompt meminta 45 kata; jauh di atas itu berarti model dipancing atau melantur


def escalation_line(username: str) -> str:
    username = spoken_name(username)
    return f"Kak {username}, pertanyaannya aku cek ke admin dulu ya, ditunggu sebentar."


# Tanggapan spontan tanpa LLM supaya cepat. Tidak menyebut fakta produk apa pun, jadi tidak perlu validator.
REACTIONS = {
    "laugh": ["Hehe, Kak {n} bisa aja deh.", "Aduh, Kak {n} bikin suasana jadi rame nih.", "Hehe, seru banget sih chat-nya, Kak {n}."],
    "love": ["Aw, makasih ya Kak {n}, baik banget.", "Wah, Kak {n} manis banget komentarnya, makasih ya.", "Makasih Kak {n}, jadi makin semangat nih."],
    "thanks": ["Sama-sama ya, Kak {n}.", "Sama-sama Kak {n}, makasih juga udah nemenin di sini."],
    "buy": ["Wah, makasih banyak ya, Kak {n}!", "Asyik, makasih ya Kak {n}, udah belanja di sini."],
}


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
        self.openings: deque[str] = deque(maxlen=5)  # supaya cara menyambung ke pertanyaan tidak itu-itu saja

    async def answer(self, username: str, comment: str, focus_item_id: int | None) -> ReplyResult:
        t0 = time.monotonic()
        pack: FactPack = self.kb.facts_for_comment(comment, focus_item_id)
        payload = {
            "task": "reply",
            "username": username,
            "comment": comment,
            "focus_item_id": focus_item_id,
            "facts": pack.render(),
            "recent_openings": list(self.openings),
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

        # Pastikan nama penanya disebut, dalam bentuk yang aman diucapkan (tanpa angka dari username).
        name = spoken_name(username)
        if username.lower() in draft.lower() and name.lower() != username.lower():
            draft = re.sub(rf"(?<![\w.]){re.escape(username)}(?!\w)", name, draft, flags=re.IGNORECASE)
        if name.lower() not in draft.lower():
            draft = f"Oh iya, ini Kak {name} tanya ya. {draft}"

        known = pack.by_id()
        used = [i for i in out.get("used_fact_ids", []) if i in known]
        check = validate(draft, pack, comment=comment)
        if len(draft) > MAX_REPLY_CHARS or triage(draft).category in ("spam", "abuse"):
            check.ok = False
            check.reasons.append("jawaban terlalu panjang, berisi tautan, atau berisi kata kasar")
        if not check.ok:
            log.info("Jawaban ditolak validator: %s | %s", draft, check.reasons)
            res = self._escalate(username, "validator: " + "; ".join(check.reasons), t0, pack)
            res.rejected_draft = draft
            return res
        self.openings.append(" ".join(draft.split()[:8]))
        return ReplyResult(text=draft, fact_ids=used, latency_ms=int((time.monotonic() - t0) * 1000),
                           item_ids=pack.item_ids)

    @staticmethod
    def _escalate(username: str, note: str, t0: float, pack: FactPack) -> ReplyResult:
        return ReplyResult(text=escalation_line(username), escalated=True, admin_note=note,
                           latency_ms=int((time.monotonic() - t0) * 1000), item_ids=pack.item_ids)
