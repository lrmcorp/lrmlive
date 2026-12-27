"""Validator fakta deterministik (di luar LLM), penjaga aturan wajib no. 1.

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
from ..textutil import extract_numbers, extract_numbers_detail

FREE_SHIP = r"\b(gratis ongkir|free ongkir|ongkir gratis|bebas ongkir|free shipping|gratis ongkos kirim|ongkir 0)\b"
PROMO_TERMS = r"\b(voucher|diskon|promo|cashback|potongan|flash ?sale|kode|gratis ongkir|free ongkir|ongkir gratis" \
              r"|bebas ongkir|free shipping|gratis ongkos kirim|ongkir 0)\b"
STOCK_TERMS = r"\b(ready|tersedia|masih ada|stok|stock|habis|sold ?out|tinggal|kosong|sisa)\b"
RETUR_TERMS = r"\b(retur|return|refund|tukar|pengembalian)\b"
CLAIM_TERMS = [
    "sembuh", "menyembuhkan", "obat", "mengobati", "menurunkan", "kolesterol", "diabetes", "kanker", "asam urat",
    "hipertensi", "darah tinggi", "antibakteri", "anti bakteri", "bpom", "halal", "original", "ori", "asli",
    "garansi", "dijamin", "100%", "pasti", "terbukti", "klinis", "aman untuk", "tanpa efek samping", "pelangsing",
    "memutihkan", "glowing", "ampuh", "meredakan", "khasiat", "berkhasiat", "manjur", "mujarab", "menghilangkan",
]
# Komentar penonton boleh "meminjamkan" angka hanya untuk jumlah kecil (2 pcs, ukuran 40), bukan harga atau persen.
COMMENT_NUMBER_MAX = 100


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
    # "Habis ini" sebagai kata sambung berarti "setelah ini", bukan stok habis.
    low = re.sub(r"(^|[,.!?]\s*|\b(?:nah|terus|jadi|dan|oke)\s+)habis (?=(?:ini|itu)\b)", r"\1setelah ", low)
    fact_text = " ".join(f.text for f in pack.facts).lower()
    ids = [f.id for f in pack.facts]

    allowed = _allowed_numbers([f.text for f in pack.facts])
    # Angka uang hanya boleh berasal dari fakta harga dan promo, bukan dari "3 hari" di kebijakan retur.
    money_ok = _allowed_numbers([f.text for f in pack.facts if f.id.startswith(("price:", "promo:"))])
    from_comment = {(v, k) for v, k, money in extract_numbers_detail(comment)
                    if k == "number" and not money and v <= COMMENT_NUMBER_MAX}
    for val, kind, money in extract_numbers_detail(text):
        label = f"{val:g}{'%' if kind == 'percent' else ''}"
        if kind == "invalid":
            reasons.append("angka yang tidak bisa dicek terhadap basis pengetahuan")
        elif money and (val, kind) not in money_ok:
            reasons.append(f"harga {label} tidak ada di fakta harga atau promo")
        elif (val, kind) not in allowed and not (not money and (val, kind) in from_comment):
            reasons.append(f"angka {label} tidak ada di basis pengetahuan")

    # Harga normal atau coret hanya boleh disebut sebagai harga normal, bukan harga sekarang.
    price_facts = [f.text for f in pack.facts if f.id.startswith("price:")]
    normal = _allowed_numbers([m.group(1) for t in price_facts
                               for m in re.finditer(r"(?:harga normal|harga coret|sebelumnya)\s*(Rp\s*[\d.,]+)", t, re.I)])
    current = _allowed_numbers([re.sub(r"\((?:[^)]*)\)", "", t) for t in price_facts])
    promo_only = money_ok - _allowed_numbers(price_facts)
    for val, kind, money in extract_numbers_detail(text):
        if not money:
            continue
        if (val, kind) in normal and (val, kind) not in current \
                and not re.search(r"\b(normal\w*|coret\w*|sebelum\w*|aslinya|dari)\b", low):
            reasons.append(f"harga normal {val:g} disebut seperti harga sekarang")
        if (val, kind) in promo_only and re.search(r"\bharga\w*\b", low) \
                and not re.search(r"\b(potongan|voucher|diskon|hemat|minimal|min\.?|cashback)\b", low):
            reasons.append(f"angka promo {val:g} disebut sebagai harga")

    # Angka stok ("sisa 3") harus dari fakta stok; "habis" atau "kosong" juga harus didukung fakta stok.
    stock_texts = [f.text for f in pack.facts if f.id.startswith("stock:")]
    stock_nums = _allowed_numbers(stock_texts)
    for m in re.finditer(r"\b(?:sisa|tinggal|stok|stock)\s+(?:[a-z]+\s+)?(\d+)\b", low):
        if (float(m.group(1)), "number") not in stock_nums:
            reasons.append(f"stok {m.group(1)} tidak ada di fakta stok")
    if re.search(r"\b(habis|kosong|sold ?out)\b", low) \
            and not any(re.search(r"habis|kosong|sold ?out|\b0\b", t, re.I) for t in stock_texts):
        reasons.append("menyebut stok habis tanpa fakta stok habis")

    if re.search(FREE_SHIP, low):
        if not re.search(r"gratis ongkir|free ongkir|ongkir gratis|bebas ongkir|gratis ongkos kirim", fact_text):
            reasons.append("menyebut gratis ongkir tanpa fakta gratis ongkir")
    elif re.search(PROMO_TERMS, low) and not any(i.startswith("promo:") for i in ids):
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
