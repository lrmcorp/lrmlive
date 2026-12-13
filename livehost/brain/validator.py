"""Validator fakta deterministik (di luar LLM) — penjaga aturan wajib no. 1.

Setiap kalimat yang akan diucapkan dicek terhadap fakta KB:
  * angka / harga / persen harus muncul di fakta (atau di komentar penanya),
  * menyebut promo/voucher/diskon/gratis ongkir harus didukung fakta promo,
  * menyebut stok harus didukung fakta stok yang segar,
  * menyebut retur/refund harus didukung fakta kebijakan retur,
  * klaim manfaat/kesehatan/keaslian harus ada di teks fakta.
Kalau gagal, kalimat TIDAK diucapkan.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..kb.store import FactPack
from ..textutil import extract_numbers

PROMO_TERMS = r"\b(voucher|diskon|promo|cashback|potongan|gratis ongkir|free ongkir|flash ?sale|kode)\b"
STOCK_TERMS = r"\b(ready|tersedia|masih ada|stok|stock|habis|sold ?out|tinggal)\b"
RETUR_TERMS = r"\b(retur|return|refund|tukar|pengembalian)\b"
CLAIM_TERMS = [
    "sembuh", "menyembuhkan", "obat", "mengobati", "menurunkan", "kolesterol", "diabetes", "kanker", "asam urat",
    "hipertensi", "darah tinggi", "antibakteri", "anti bakteri", "bpom", "halal", "original", "ori", "asli",
    "garansi", "dijamin", "100%", "pasti", "terbukti", "klinis", "aman untuk", "tanpa efek samping", "pelangsing",
    "memutihkan", "glowing",
]


@dataclass
class ValidationResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def _allowed_numbers(texts: list[str]) -> set[tuple[float, str]]:
    allowed: set[tuple[float, str]] = set()
    for t in texts:
        allowed.update(extract_numbers(t))
    return allowed


def validate(text: str, pack: FactPack, comment: str = "") -> ValidationResult:
    reasons: list[str] = []
    low = text.lower()
    fact_text = " ".join(f.text for f in pack.facts).lower()
    ids = [f.id for f in pack.facts]

    allowed = _allowed_numbers([f.text for f in pack.facts] + [comment])
    for val, kind in extract_numbers(text):
        if (val, kind) not in allowed:
            reasons.append(f"angka {val:g}{'%' if kind == 'percent' else ''} tidak ada di basis pengetahuan")

    if re.search(PROMO_TERMS, low):
        has_promo = any(i.startswith("promo:") for i in ids)
        mentions_free_ship = re.search(r"gratis ongkir|free ongkir", low)
        if not has_promo and not (mentions_free_ship and "gratis ongkir" in fact_text):
            reasons.append("menyebut promo tanpa fakta promo aktif")

    if re.search(STOCK_TERMS, low) and not any(i.startswith("stock:") for i in ids):
        reasons.append("menyebut stok tanpa data stok yang segar")

    if re.search(RETUR_TERMS, low) and "policy:retur" not in ids:
        reasons.append("menyebut retur tanpa fakta kebijakan retur")

    for term in CLAIM_TERMS:
        pattern = rf"(?<![a-z]){re.escape(term)}(?![a-z])"
        if re.search(pattern, low) and not re.search(pattern, fact_text):
            reasons.append(f"klaim '{term}' tidak ada di basis pengetahuan")

    return ValidationResult(ok=not reasons, reasons=reasons)
