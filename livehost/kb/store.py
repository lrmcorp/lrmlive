"""Basis pengetahuan: ubah data toko menjadi fakta yang boleh diucapkan AI.

Setiap fakta punya `id` supaya setiap ucapan bisa dilacak ke sumbernya (log).
Fakta harga/stok yang lebih tua dari batas umur (default 15 menit) TIDAK
diberikan ke AI; diganti fakta "sedang diperbarui" tanpa angka.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..db import Policy, Product, Promo, as_utc
from ..textutil import rupiah, tokens

POLICY_KEYWORDS = {
    "retur": {"retur", "return", "tukar", "balikin", "refund", "kekecilan", "kebesaran", "rusak"},
    "ongkir": {"ongkir", "ongkos", "kirim", "pengiriman", "ekspedisi", "sampai", "jne", "jnt"},
    "cod": {"cod", "bayar", "ditempat"},
    "garansi": {"garansi", "warranty"},
}


@dataclass
class Fact:
    id: str
    text: str
    item_id: int | None = None


@dataclass
class FactPack:
    facts: list[Fact] = field(default_factory=list)
    item_ids: list[int] = field(default_factory=list)

    def by_id(self) -> dict[str, Fact]:
        return {f.id: f for f in self.facts}

    def render(self) -> str:
        return "\n".join(f"[{f.id}] {f.text}" for f in self.facts) or "(tidak ada fakta)"


class KnowledgeBase:
    def __init__(self, sessionmaker, max_age_sec: int = 900):
        self.sm = sessionmaker
        self.max_age = timedelta(seconds=max_age_sec)

    def _fresh(self, ts: datetime, now: datetime) -> bool:
        return now - as_utc(ts) <= self.max_age

    def products(self) -> list[Product]:
        with self.sm() as s:
            return list(
                s.scalars(
                    select(Product).where(Product.active).options(selectinload(Product.variants)).order_by(Product.item_id)
                )
            )

    def product(self, item_id: int) -> Product | None:
        with self.sm() as s:
            return s.scalars(
                select(Product).where(Product.item_id == item_id).options(selectinload(Product.variants))
            ).first()

    def product_facts(self, p: Product, now: datetime | None = None) -> list[Fact]:
        now = now or datetime.now(timezone.utc)
        facts = [Fact(f"prod:{p.item_id}", f"Produk: {p.name}. {p.description[:400]}".strip(), p.item_id)]
        for i, claim in enumerate(p.claims or []):
            facts.append(Fact(f"claim:{p.item_id}:{i}", f"Klaim yang boleh disebut untuk {p.name}: {claim}", p.item_id))
        for v in p.variants:
            label = f"{p.name}" + (f" varian {v.name}" if v.name else "")
            if not self._fresh(v.updated_at, now):
                facts.append(Fact(f"stale:{v.model_id}", f"{label}: data harga dan stok sedang diperbarui, belum bisa disebut.", p.item_id))
                continue
            price = f"{label}: harga {rupiah(v.price)}"
            if v.original_price and v.original_price > v.price:
                price += f" (harga normal {rupiah(v.original_price)})"
            facts.append(Fact(f"price:{v.model_id}", price, p.item_id))
            stock = "stok habis" if v.stock <= 0 else (f"stok tinggal {v.stock}" if v.stock <= 10 else "stok tersedia")
            facts.append(Fact(f"stock:{v.model_id}", f"{label}: {stock}", p.item_id))
        return facts

    def promo_facts(self, now: datetime | None = None) -> list[Fact]:
        now = now or datetime.now(timezone.utc)
        with self.sm() as s:
            promos = list(s.scalars(select(Promo)))
        out = []
        for pr in promos:
            if pr.start_at and as_utc(pr.start_at) > now:
                continue
            if pr.end_at and as_utc(pr.end_at) < now:
                continue
            code = f" (kode {pr.code})" if pr.code else ""
            out.append(Fact(f"promo:{pr.id}", f"Promo aktif - {pr.name}{code}: {pr.detail}"))
        return out

    def policy_facts(self, keys: set[str] | None = None) -> list[Fact]:
        with self.sm() as s:
            pols = list(s.scalars(select(Policy)))
        return [Fact(f"policy:{p.key}", f"Kebijakan {p.key}: {p.text}") for p in pols if keys is None or p.key in keys]

    def match_products(self, text: str) -> list[Product]:
        tk = tokens(text)
        scored = []
        for p in self.products():
            name_tokens = tokens(p.name)
            for a in p.aliases or []:
                name_tokens |= tokens(a)  # "kaos polos" harus cocok per kata
            for v in p.variants:
                name_tokens |= tokens(v.name)
            score = len(tk & name_tokens)
            if score:
                scored.append((score, p))
        scored.sort(key=lambda x: -x[0])
        return [p for _, p in scored[:2]]

    def facts_for_comment(self, text: str, focus_item_id: int | None) -> FactPack:
        """Fakta yang relevan untuk satu komentar."""
        matched = self.match_products(text)
        if not matched and focus_item_id:
            p = self.product(focus_item_id)
            matched = [p] if p else []
        tk = tokens(text)
        policy_keys = {k for k, kws in POLICY_KEYWORDS.items() if tk & kws}
        pack = FactPack(item_ids=[p.item_id for p in matched])
        for p in matched:
            pack.facts.extend(self.product_facts(p))
        pack.facts.extend(self.promo_facts())
        pack.facts.extend(self.policy_facts(policy_keys or None))
        return pack

    def facts_for_product(self, item_id: int) -> FactPack:
        p = self.product(item_id)
        pack = FactPack(item_ids=[item_id] if p else [])
        if p:
            pack.facts.extend(self.product_facts(p))
        pack.facts.extend(self.promo_facts())
        return pack


def upsert(session: Session, obj) -> None:
    session.merge(obj)
