"""Utilitas teks bahasa Indonesia: format rupiah, ekstraksi angka, terbilang."""

from __future__ import annotations

import re

_SATUAN = ["", "satu", "dua", "tiga", "empat", "lima", "enam", "tujuh", "delapan", "sembilan",
           "sepuluh", "sebelas"]


def rupiah(value: float) -> str:
    return "Rp" + f"{int(round(value)):,}".replace(",", ".")


def terbilang(n: int) -> str:
    """Angka -> kata (untuk TTS). terbilang(125000) == 'seratus dua puluh lima ribu'."""
    if n < 0:
        return "minus " + terbilang(-n)
    if n < 12:
        return _SATUAN[n] if n else "nol"
    if n < 20:
        return terbilang(n - 10) + " belas"
    if n < 100:
        return (terbilang(n // 10) + " puluh " + (terbilang(n % 10) if n % 10 else "")).strip()
    if n < 200:
        return ("seratus " + (terbilang(n - 100) if n - 100 else "")).strip()
    if n < 1000:
        return (terbilang(n // 100) + " ratus " + (terbilang(n % 100) if n % 100 else "")).strip()
    if n < 2000:
        return ("seribu " + (terbilang(n - 1000) if n - 1000 else "")).strip()
    for size, word in ((10**12, "triliun"), (10**9, "miliar"), (10**6, "juta"), (10**3, "ribu")):
        if n >= size:
            head, rest = divmod(n, size)
            return (terbilang(head) + f" {word} " + (terbilang(rest) if rest else "")).strip()
    return str(n)


# Angka dengan satuan: "Rp 120.000", "120rb", "120 ribu", "1,5jt", "120k", "10%".
_NUM_RE = re.compile(
    r"(?P<rp>rp\.?\s*)?(?P<num>\d+(?:[.,]\d+)*)\s*(?P<unit>%|persen|rb|ribu|k\b|jt|juta)?",
    re.IGNORECASE,
)


def _to_float(raw: str, has_unit: bool) -> float:
    # "120.000" -> 120000 ; "1,5" -> 1.5 ; "1.5" + unit -> 1.5
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):
        return float(raw.replace(".", ""))
    if re.fullmatch(r"\d{1,3}(,\d{3})+", raw) and not has_unit:
        return float(raw.replace(",", ""))
    return float(raw.replace(",", "."))


def extract_numbers(text: str) -> list[tuple[float, str]]:
    """Kembalikan daftar (nilai, jenis) dengan jenis 'percent' atau 'number'."""
    out = []
    for m in _NUM_RE.finditer(text):
        unit = (m.group("unit") or "").lower()
        try:
            val = _to_float(m.group("num"), bool(unit))
        except ValueError:
            continue
        if unit in ("%", "persen"):
            out.append((val, "percent"))
            continue
        if unit in ("rb", "ribu", "k"):
            val *= 1_000
        elif unit in ("jt", "juta"):
            val *= 1_000_000
        out.append((round(val, 2), "number"))
    return out


def speakable(text: str) -> str:
    """Ubah teks agar enak dibaca TTS: Rp120.000 -> seratus dua puluh ribu rupiah."""

    def rp(m: re.Match) -> str:
        val = _to_float(m.group(1), False)
        return terbilang(int(val)) + " rupiah"

    text = re.sub(r"[Rr]p\.?\s*(\d+(?:[.,]\d{3})*)", rp, text)
    text = re.sub(r"(\d+)\s*%", lambda m: terbilang(int(m.group(1))) + " persen", text)
    text = re.sub(r"\d+(?:\.\d{3})+", lambda m: terbilang(int(m.group(0).replace(".", ""))), text)
    text = re.sub(r"\b\d+\b", lambda m: terbilang(int(m.group(0))), text)
    return text


def tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 1}


def ngrams(text: str, n: int = 3) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {tuple(words[i : i + n]) for i in range(max(0, len(words) - n + 1))}


def similarity(a: str, b: str, n: int = 3) -> float:
    ga, gb = ngrams(a, n), ngrams(b, n)
    if not ga or not gb:
        return 1.0 if a.strip().lower() == b.strip().lower() else 0.0
    return len(ga & gb) / len(ga | gb)
