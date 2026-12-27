"""Mesin naskah (brief komponen 2) + penjaga anti-ulang."""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field

from ..kb.store import Fact, KnowledgeBase
from ..textutil import similarity
from .llm import LLM, LLMError
from .prompts import SCRIPT_SCHEMA, STYLE_SCHEMA, STYLE_SYSTEM, script_system
from .validator import validate

log = logging.getLogger(__name__)


@dataclass
class ScriptLine:
    text: str
    fact_ids: list[str] = field(default_factory=list)
    item_id: int | None = None
    kind: str = "script"
    media: str | None = None  # foto atau video demo yang tampil selama kalimat ini


class RepetitionGuard:
    """Tolak kalimat yang terlalu mirip dengan ucapan dalam jendela waktu tertentu (default 2 jam)."""

    def __init__(self, window_sec: float = 7200, threshold: float = 0.5, clock=time.monotonic):
        self.window, self.threshold, self.clock = window_sec, threshold, clock
        self.history: deque[tuple[float, str]] = deque()

    def _trim(self) -> None:
        cutoff = self.clock() - self.window
        while self.history and self.history[0][0] < cutoff:
            self.history.popleft()

    def is_repeat(self, text: str) -> bool:
        self._trim()
        return any(similarity(text, old) >= self.threshold for _, old in self.history)

    def add(self, text: str) -> None:
        self.history.append((self.clock(), text))

    def recent(self, n: int = 12) -> list[str]:
        self._trim()
        return [t for _, t in list(self.history)[-n:]]


class ScriptEngine:
    def __init__(self, llm: LLM, kb: KnowledgeBase, guard: RepetitionGuard, style: str = "", effort: str = "medium"):
        self.llm, self.kb, self.guard, self.effort = llm, kb, guard, effort
        self.system = script_system(style)
        self.pending = list  # kalimat yang sudah ditulis tetapi belum diucapkan

    async def segment(self, item_id: int | None, segment: str = "detail", attempts: int = 2,
                      step: str | None = None) -> list[ScriptLine]:
        """`step`: penjelasan satu langkah demo dari pemilik, menjadi fakta tambahan untuk segment "demo"."""
        pack = self.kb.facts_for_product(item_id) if item_id else self.kb.facts_for_product(-1)
        if step:
            pack.facts.append(Fact("demo:langkah", f"Langkah demo yang sedang tampil di layar: {step}"))
        for _ in range(attempts):
            pending = self.pending()
            payload = {
                "task": "script",
                "segment": segment,
                "item_id": item_id,
                "facts": pack.render(),
                "recent_utterances": self.guard.recent() + pending,
            }
            try:
                out = await self.llm.json(self.system, json.dumps(payload, ensure_ascii=False), SCRIPT_SCHEMA,
                                          effort=self.effort, max_tokens=4000)
            except LLMError as e:
                log.warning("Naskah gagal dibuat: %s", e)
                continue
            known = pack.by_id()
            lines: list[ScriptLine] = []
            for ln in out.get("lines", []):
                text = (ln.get("text") or "").strip()
                if not text:
                    continue
                check = validate(text, pack)
                if not check.ok:
                    log.info("Kalimat naskah dibuang (validator): %s | %s", text, check.reasons)
                    continue
                queued = pending + [x.text for x in lines]
                if self.guard.is_repeat(text) or any(similarity(text, q) >= self.guard.threshold for q in queued):
                    log.info("Kalimat naskah dibuang (berulang): %s", text)
                    continue
                kind = "cta" if segment == "cta" else "voucher" if segment == "voucher" else "script"
                lines.append(ScriptLine(text, [i for i in ln.get("fact_ids", []) if i in known], item_id, kind))
            if lines:
                return lines
        return []


async def build_style_guide(llm: LLM, transcripts: list[str]) -> str:
    joined = "\n\n---\n\n".join(t[:20000] for t in transcripts)
    payload = {"task": "style_guide", "transcripts": joined}
    out = await llm.json(STYLE_SYSTEM, json.dumps(payload, ensure_ascii=False), STYLE_SCHEMA, effort="high",
                         max_tokens=8000)
    return out["style_guide"]
