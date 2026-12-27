"""Antarmuka LLM. `ClaudeLLM` untuk produksi, `FakeLLM` untuk demo/test tanpa API."""

from __future__ import annotations

import json
import logging
import random
import re
from typing import Protocol

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    async def json(self, system: str, user: str, schema: dict, effort: str = "low", max_tokens: int = 2000) -> dict: ...


# Model yang mendukung fallback sisi server saat ada penolakan (refusal).
_FALLBACK_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5")


class ClaudeLLM:
    """Claude lewat SDK resmi `anthropic`.

    - System prompt (aturan + gaya bicara) stabil dan di-cache.
    - Fakta KB dan komentar ada di pesan user (berubah tiap request).
    - Output dipaksa JSON lewat structured outputs.
    """

    def __init__(self, model: str, timeout: float = 8.0):
        import anthropic

        self.anthropic = anthropic
        self.client = anthropic.AsyncAnthropic(timeout=timeout, max_retries=1)
        self.model = model

    async def json(self, system: str, user: str, schema: dict, effort: str = "low", max_tokens: int = 2000) -> dict:
        kwargs = dict(
            model=self.model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
        if self.model in _FALLBACK_MODELS:
            kwargs["betas"] = ["server-side-fallback-2026-07-01"]
            kwargs["fallbacks"] = "default"
        # Naskah dan panduan gaya jauh lebih panjang dari balasan; batas 8 detik memutusnya di tengah jalan.
        if max_tokens > 2000:
            kwargs["timeout"] = 30.0 if max_tokens <= 4000 else 180.0
        try:
            resp = await self.client.beta.messages.create(**kwargs)
        except self.anthropic.RateLimitError as e:
            raise LLMError(f"rate limit: {e}") from e
        except self.anthropic.APIStatusError as e:
            raise LLMError(f"API {e.status_code}: {e.message}") from e
        except self.anthropic.APIConnectionError as e:
            raise LLMError(f"koneksi: {e}") from e
        except self.anthropic.APIError as e:
            raise LLMError(f"API: {e}") from e
        if resp.stop_reason == "refusal":
            raise LLMError("model menolak menjawab")
        if resp.stop_reason == "max_tokens":
            raise LLMError("jawaban terpotong (max_tokens)")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError(f"JSON tidak valid: {text[:200]}") from e


class FakeLLM:
    """LLM tiruan berbasis aturan untuk demo dan test. Hanya memakai fakta yang diberikan."""

    def __init__(self, seed: int | None = None):
        self.rng = random.Random(seed)

    async def json(self, system: str, user: str, schema: dict, effort: str = "low", max_tokens: int = 2000) -> dict:
        payload = json.loads(user)
        task = payload.get("task")
        if task == "reply":
            return self._reply(payload)
        if task == "script":
            return self._script(payload)
        if task == "style_guide":
            return {"style_guide": "Sapaan: 'Kak'. Gaya santai, kalimat pendek, sering mengajak checkout."}
        raise LLMError(f"task tidak dikenal: {task}")

    @staticmethod
    def _facts(payload: dict) -> list[tuple[str, str]]:
        out = []
        for line in payload.get("facts", "").splitlines():
            m = re.match(r"\[(.+?)\] (.*)", line)
            if m:
                out.append((m.group(1), m.group(2)))
        return out

    def _reply(self, p: dict) -> dict:
        q = p["comment"].lower()
        name = p["username"]
        facts = self._facts(p)

        def pick(prefix: str) -> list[tuple[str, str]]:
            return [f for f in facts if f[0].startswith(prefix)]

        if any(w in q for w in ("sembuh", "obat", "asam urat", "diabetes", "kolesterol")):
            return {"reply": "", "used_fact_ids": [], "needs_admin": True, "admin_note": "pertanyaan klaim kesehatan"}
        chosen: list[tuple[str, str]] = []
        if any(w in q for w in ("harga", "berapa", "brp")) and "ongkir" not in q:
            chosen = pick("price:")[:2]
        elif any(w in q for w in ("voucher", "promo", "diskon")):
            chosen = pick("promo:")[:1]
        elif any(w in q for w in ("ready", "stok", "ada", "masih")):
            chosen = pick("stock:")[:3]
        elif "ongkir" in q:
            chosen = pick("policy:ongkir")
        elif "retur" in q or "tukar" in q:
            chosen = pick("policy:retur")
        elif "cod" in q:
            chosen = pick("policy:cod")
        elif "bahan" in q:
            chosen = pick("prod:")[:1]
        if not chosen:
            return {"reply": "", "used_fact_ids": [], "needs_admin": True, "admin_note": "tidak ada fakta yang cocok"}
        body = "; ".join(t for _, t in chosen)
        return {"reply": f"Oh iya, ini Kak {name} tanya. Nah, jadi gini Kak, {body} ya!", "used_fact_ids": [i for i, _ in chosen],
                "needs_admin": False, "admin_note": ""}

    def _script(self, p: dict) -> dict:
        facts = self._facts(p)
        kind = p.get("segment", "detail")
        prods = [t for i, t in facts if i.startswith("prod:")]
        sold_out = {i.split(":", 1)[1] for i, t in facts if i.startswith("stock:") and "habis" in t}
        prices = [(i, t) for i, t in facts if i.startswith("price:") and i.split(":", 1)[1] not in sold_out]
        promos = [(i, t) for i, t in facts if i.startswith("promo:")]
        openers = ["Oke guys,", "Nah kakak-kakak,", "Lanjut ya,", "Jadi gini kak,", "Yuk merapat,"]
        lines = []
        if kind == "voucher" and promos:
            i, t = self.rng.choice(promos)
            lines.append({"text": f"{self.rng.choice(openers)} jangan lupa pakai {t.split(' - ', 1)[-1]}",
                          "fact_ids": [i]})
        elif kind == "demo":
            step = next((t for i, t in facts if i == "demo:langkah"), "").split(": ", 1)[-1]
            lines.append({"text": f"{self.rng.choice(openers)} lihat di layar, {step}", "fact_ids": ["demo:langkah"]})
        elif kind == "topic":
            lines.append({"text": self.rng.choice(["Ngomong-ngomong, Kakak lebih suka warna terang atau gelap?",
                                                   "Terus kalau buat kondangan, Kakak biasanya pilih model apa?",
                                                   "Eh, sambil lihat-lihat, siapa yang lagi cari kado nih?"]), "fact_ids": []})
        elif kind == "cta":
            lines.append({"text": f"{self.rng.choice(openers)} langsung klik keranjang kuning ya, "
                                  f"checkout sekarang mumpung lagi live!", "fact_ids": []})
        else:
            if prods:
                lines.append({"text": f"{self.rng.choice(openers)} sekarang kita bahas {prods[0].split('. ')[0][8:]}.",
                              "fact_ids": [f"prod:{p.get('item_id')}"]})
            for i, t in self.rng.sample(prices, k=min(2, len(prices))):
                lines.append({"text": f"{self.rng.choice(openers)} {t.split(': ', 1)[0]} cuma "
                                      f"{t.split('harga ', 1)[-1]}.", "fact_ids": [i]})
        return {"lines": lines}
