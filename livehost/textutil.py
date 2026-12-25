"""Utilitas teks bahasa Indonesia: format rupiah, ekstraksi angka, terbilang."""

from __future__ import annotations

import re

# Kata kasar: komentar berisi kata ini tidak dijawab, dan tidak pernah ikut diucapkan sebagai nama penonton.
ABUSE_WORDS = {"anjing", "bangsat", "goblok", "tolol", "kontol", "babi", "bego", "penipu"}


def err_text(e: BaseException) -> str:
    """Pesan kesalahan yang tidak pernah kosong (httpx.ReadTimeout, misalnya, tidak membawa teks)."""
    return str(e).strip() or f"tidak ada jawaban dari server ({type(e).__name__})"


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
    # "120.000" -> 120000 ; "1,5" -> 1.5 ; "1.5" + unit -> 1.5 ; "25.000,00" -> 25000.0
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):
        return float(raw.replace(".", ""))
    if re.fullmatch(r"\d{1,3}(\.\d{3})+,\d+", raw):
        return float(raw.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d{1,3}(,\d{3})+", raw) and not has_unit:
        return float(raw.replace(",", ""))
    return float(raw.replace(",", "."))


_WORD_VAL = {w: i for i, w in enumerate(_SATUAN) if w} | {"se": 1}
_SLANG = {"gopek": 500, "cepek": 100, "seceng": 1000, "noceng": 2000, "goceng": 5000, "ceban": 10000,
          "goban": 50000, "gocap": 50, "jigo": 25, "sejuta": 1_000_000, "seribu": 1000, "seratus": 100}
_NUM_WORD = r"(?:satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|sepuluh|sebelas|se)"
_SCALE = r"(?:belas|puluh|ratus|ribu|juta)"
_WORDS_RE = re.compile(
    rf"\b(?:{_NUM_WORD}\s*{_SCALE}(?:\s+(?:{_NUM_WORD}|{_SCALE}))*|seratus|seribu|sejuta)\b(?:\s+(?P<pct>persen))?"
    rf"|\b(?P<slang>gopek|cepek|seceng|noceng|goceng|ceban|goban|gocap|jigo)\b",
    re.IGNORECASE,
)


def _words_value(phrase: str) -> int:
    total, cur = 0, 0
    for w in re.findall(r"[a-z]+", phrase.lower()):
        if w in ("seratus", "seribu", "sejuta"):
            w = {"seratus": "ratus", "seribu": "ribu", "sejuta": "juta"}[w]
            cur = cur or 1
        if w in _WORD_VAL:
            cur += _WORD_VAL[w]
        elif w == "belas":
            cur = (cur or 1) + 10
        elif w == "puluh":
            cur = (cur or 1) * 10
        elif w == "ratus":
            cur = (cur or 1) * 100
        elif w in ("ribu", "juta"):
            total += (cur or 1) * (1000 if w == "ribu" else 1_000_000)
            cur = 0
    return total + cur


def extract_numbers_detail(text: str) -> list[tuple[float, str, bool]]:
    """(nilai, jenis, uang). Jenis 'percent', 'number', atau 'invalid' (angka yang tidak bisa dibaca: tolak).
    Ikut membaca angka yang dieja ("lima puluh ribu") dan slang ("goceng")."""
    out = []
    for m in _NUM_RE.finditer(text):
        unit = (m.group("unit") or "").lower()
        money = bool(m.group("rp")) or unit in ("rb", "ribu", "k", "jt", "juta")
        try:
            val = _to_float(m.group("num"), bool(unit))
        except ValueError:
            out.append((float("nan"), "invalid", money))
            continue
        if unit in ("%", "persen"):
            out.append((val, "percent", False))
            continue
        if unit in ("rb", "ribu", "k"):
            val *= 1_000
        elif unit in ("jt", "juta"):
            val *= 1_000_000
        out.append((round(val, 2), "number", money))
    for m in _WORDS_RE.finditer(text):
        if m.group("slang"):
            out.append((float(_SLANG[m.group("slang").lower()]), "number", True))
            continue
        phrase = m.group(0)
        if m.group("pct"):
            out.append((float(_words_value(phrase[: m.start("pct") - m.start()])), "percent", False))
        else:
            out.append((float(_words_value(phrase)), "number", bool(re.search(r"ribu|juta", phrase, re.I))))
    return out


def extract_numbers(text: str) -> list[tuple[float, str]]:
    """Kembalikan daftar (nilai, jenis) dengan jenis 'percent', 'number', atau 'invalid'."""
    return [(v, k) for v, k, _ in extract_numbers_detail(text)]


def spoken_name(username: str, limit: int = 24) -> str:
    """Nama penonton yang aman diucapkan: tanpa angka dan simbol, supaya nama seperti 'diskon90persen'
    tidak terdengar seperti janji harga. 'rina_21' -> 'rina'."""
    words = re.sub(r"[^A-Za-zÀ-ÿ]+", " ", username).split()
    words = [w for w in words if not re.fullmatch(
        r"(?i)(rp|rb|ribu|jt|juta|k|persen|diskon|promo|gratis|ongkir|voucher|cashback|murah|harga|free)", w)
             and w.lower() not in ABUSE_WORDS]
    name = " ".join(words)[:limit].strip()
    return name or "kak"


def speakable(text: str) -> str:
    """Ubah teks agar enak dibaca TTS: Rp120.000 -> seratus dua puluh ribu rupiah."""

    def rp(m: re.Match) -> str:
        val = _to_float(m.group(1), False)
        return terbilang(int(val)) + " rupiah"

    def unit(m: re.Match) -> str:
        whole, frac, u = m.group(1), m.group(2), m.group(3).lower()
        word = "ribu" if u in ("rb", "ribu", "k") else "juta"
        if frac:  # 1,5jt -> satu koma lima juta
            return f"{terbilang(int(whole))} koma {' '.join(terbilang(int(d)) for d in frac)} {word}"
        return f"{terbilang(int(whole))} {word}"

    # "Rp1,5jt" dan "Rp59rb" lebih dulu: tanpa ini "Rp1" terbaca sendiri dan harganya salah ucap.
    text = re.sub(r"\brp\.?\s*(\d+)(?:[.,](\d+))?\s*(rb|ribu|k|jt|juta)\b", lambda m: unit(m) + " rupiah", text,
                  flags=re.IGNORECASE)
    text = re.sub(r"\brp\.?\s*(\d+(?:[.,]\d{3})*)(?:,\d+)?", rp, text, flags=re.IGNORECASE)
    text = re.sub(r"\b(\d+)(?:[.,](\d+))?\s*(rb|ribu|k|jt|juta)\b", unit, text, flags=re.IGNORECASE)
    text = re.sub(r"(\d+)[.,](\d+)\s*(?:%|persen\b)", lambda m: f"{terbilang(int(m.group(1)))} koma "
                  f"{' '.join(terbilang(int(d)) for d in m.group(2))} persen", text)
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
