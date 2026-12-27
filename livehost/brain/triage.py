"""Triase komentar: pilih mana yang perlu dijawab, disapa, atau diabaikan."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..textutil import ABUSE_WORDS

SPAM_PATTERNS = [r"https?://", r"www\.", r"wa\.me", r"\.com\b", r"link\s*(di)?\s*bio", r"follow\s*back", r"(.)\1{6,}"]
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


MOODS = [  # urutan penting: yang pertama cocok dipakai
    ("buy", r"\b(udah|sudah|dah|barusan|habis|abis)\b.*\b(co|checkout|order|pesan|beli|bayar)\b"),
    ("thanks", r"\b(makasih|makasi|terima ?kasih|thanks|thank you|thx|tq)\b"),
    ("love", r"\b(cantik\w*|cakep|bagus\w*|keren|lucu\w*|gemes\w*|suka|kece|manis)\b|[\u2764\U0001F60D\U0001F970\U0001F525\U0001F44D]"),
    ("laugh", r"(wk){2,}|(ha){2,}|(he){2,}|\bnga?kak\b|[\U0001F602\U0001F923]"),
]
NOT_HAPPY = r"\b(ga|gak|nggak|ngga|enggak|tidak|tdk|bukan|kurang|jelek|kecewa|rusak|lama|mahal|palsu|bohong|parah)\b"


def mood(text: str) -> str | None:
    """Suasana obrolan biasa yang pantas ditanggapi. Keluhan tidak pernah dibalas dengan tawa atau terima kasih."""
    t = text.lower()
    if re.search(NOT_HAPPY, t):
        return None
    return next((m for m, p in MOODS if re.search(p, t)), None)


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
