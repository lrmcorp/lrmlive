"""Kebiasaan menjawab manusia, dipelajari dari balasan admin dan transkrip live toko sendiri.

Semuanya dihitung di server ini. Yang masuk ke prompt hanya ringkasan kebiasaan (panjang kalimat, partikel, ajakan),
bukan kalimat aslinya, supaya nama pembeli dan harga lama tidak ikut terbawa. Sifat tiap host tetap berbeda karena
diambil dari host.json; bagian ini hanya memberi patokan umum cara manusia bicara.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from statistics import median

from sqlalchemy import select

from ..db import Utterance

MIN_SAMPLES = 20  # di bawah ini kebiasaannya belum bisa dipercaya
MAX_SAMPLES = 1000
PARTICLES = ("ya", "sih", "kok", "deh", "dong", "nih", "loh", "lho", "kan", "tuh", "yuk", "nah")
BASELINE = """
CARA MANUSIA MENJAWAB (patokan umum):
- Jawab inti pertanyaannya dulu, baru penjelasan singkat. Pertanyaannya cukup disebut topiknya, jangan dibaca ulang utuh.
- Panjang jawaban berubah-ubah: pertanyaan ringan cukup satu kalimat pendek, yang teknis boleh dua kalimat.
- Jangan membuka atau menutup setiap jawaban dengan kata yang sama. Tidak semua jawaban perlu ajakan beli.
- Kalimat lisan, bukan tulisan: hindari kata seperti "merupakan", "tersebut", "selain itu", dan daftar bernomor.
"""


def words(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z]+", text.lower())


def summarize(texts: list[str]) -> str:
    """Ringkasan kebiasaan dari contoh kalimat manusia. Kosong kalau contohnya kurang."""
    texts = [t for t in texts if len(words(t)) >= 2]
    if len(texts) < MIN_SAMPLES:
        return ""
    n = len(texts)
    counts = sorted(len(words(t)) for t in texts)
    used = Counter(p for t in texts for p in set(words(t)) if p in PARTICLES)
    common = [p for p, c in used.most_common(5) if c >= n * .05]
    asks = sum(t.rstrip().endswith("?") for t in texts) / n
    lines = [f"- Dari {n} ucapan manusia di toko ini: umumnya {median(counts):.0f} kata, dari {counts[n // 10]} "
             f"sampai {counts[n * 9 // 10]} kata. Ikuti variasi panjang ini."]
    if common:
        lines.append("- Partikel yang wajar dipakai: " + ", ".join(common) + ". Jangan menumpuknya dalam satu kalimat.")
    lines.append(f"- Sekitar {asks:.0%} ucapan diakhiri pertanyaan balik ke penonton.")
    return "\n".join(lines) + "\n"


def human_texts(sm, data_dir: Path) -> list[str]:
    """Kalimat yang diketik admin saat live, ditambah transkrip live manusia di data/transcripts/."""
    with sm() as s:
        out = list(s.scalars(select(Utterance.text).where(Utterance.kind == "manual")
                             .order_by(Utterance.id.desc()).limit(MAX_SAMPLES)))
    for p in sorted((data_dir / "transcripts").glob("*.txt")):
        text = p.read_text(encoding="utf-8", errors="ignore")
        out += [t.strip() for t in re.split(r"(?<=[.!?])\s+|\n+", text) if t.strip()][:MAX_SAMPLES]
    return out


def learn(sm, data_dir: Path) -> str:
    return BASELINE + summarize(human_texts(sm, data_dir))
