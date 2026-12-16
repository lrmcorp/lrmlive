"""Triase komentar: pilih mana yang perlu dijawab, disapa, atau diabaikan."""

from __future__ import annotations

import re
from dataclasses import dataclass

SPAM_PATTERNS = [r"https?://", r"www\.", r"wa\.me", r"\.com\b", r"link\s*(di)?\s*bio", r"follow\s*back", r"(.)\1{6,}"]
ABUSE_WORDS = {"anjing", "bangsat", "goblok", "tolol", "kontol", "babi", "bego", "penipu"}
QUESTION_WORDS = {
    "berapa", "brp", "harga", "ready", "stok", "stock", "ukuran", "size", "warna", "ongkir", "cod", "retur",
    "promo", "voucher", "diskon", "bahan", "bisa", "ada", "kapan", "gimana", "bagaimana", "apa", "apakah",
    "masih", "garansi", "original", "ori", "kirim", "pengiriman", "muat", "cocok", "tukar",
}
GREETING_WORDS = {"halo", "hai", "hallo", "hi", "pagi", "siang", "sore", "malam", "assalamualaikum", "permisi", "salam"}
BUY_WORDS = {"harga", "berapa", "brp", "ready", "stok", "stock", "ukuran", "size", "warna", "ongkir", "cod", "voucher",
             "promo", "diskon", "checkout", "co"}


@dataclass
class Triage:
    category: str  # question | greeting | spam | abuse | other
    priority: int  # makin tinggi makin didahulukan


def triage(text: str) -> Triage:
    t = text.lower().strip()
    words = set(re.findall(r"[a-z]+", t))
    if any(re.search(p, t) for p in SPAM_PATTERNS):
        return Triage("spam", 0)
    if words & ABUSE_WORDS:
        return Triage("abuse", 0)
    if "?" in t or words & QUESTION_WORDS:
        prio = 3 if words & BUY_WORDS else 2
        return Triage("question", prio)
    if words & GREETING_WORDS:
        return Triage("greeting", 1)
    return Triage("other", 0)
