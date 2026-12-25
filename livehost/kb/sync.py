"""Sinkron basis pengetahuan dari Shopee, ERP (CSV), dan file manual admin.

- Shopee : produk, varian, harga, stok, voucher aktif.
- ERP    : CSV opsional (kolom: item_id,model_id,name,variant,price,original_price,stock)
           Dipakai kalau stok di ERP lebih akurat daripada di Shopee.
- Manual : `data/kb_manual.json` berisi kebijakan (retur, ongkir, COD),
           alias produk, klaim manfaat yang boleh diucapkan, dan klip demo.
"""

from __future__ import annotations

import asyncio
import csv
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, select, update

from ..db import Policy, Product, Promo, Variant, utcnow
from ..textutil import _to_float, err_text, rupiah

log = logging.getLogger(__name__)
WIB = timezone(timedelta(hours=7))


def read_manual(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def load_manual(sm, path: Path) -> None:
    if not path.exists():
        return
    data = read_manual(path)
    now = utcnow()
    listed = data.get("products") or {}
    with sm() as s:
        # File ini sumber tunggal untuk kebijakan, alias, klaim, klip, dan promo manual: yang dihapus dari file
        # tidak boleh terus diucapkan AI.
        if "policies" in data:
            s.execute(delete(Policy).where(Policy.key.not_in(list(data["policies"] or {}) or ["-"])))
        keep = [f"manual-{p['id']}" for p in data.get("promos") or []]
        s.execute(delete(Promo).where(Promo.id.like("manual-%"), Promo.id.not_in(keep or ["-"])))
        if "products" in data:
            for p in s.scalars(select(Product)):
                extra = listed.get(str(p.item_id)) or {}
                p.aliases, p.claims, p.clip_path = extra.get("aliases") or [], extra.get("claims") or [], extra.get("clip")
        for key, text in (data.get("policies") or {}).items():
            s.merge(Policy(key=key, text=text, updated_at=now))
        for item_id, extra in (data.get("products") or {}).items():
            p = s.get(Product, int(item_id))
            if not p:
                continue
            if "active" in extra:
                p.active = bool(extra["active"])
        for promo in data.get("promos") or []:
            s.merge(Promo(id=f"manual-{promo['id']}", kind=promo.get("kind", "discount"), name=promo["name"],
                          code=promo.get("code"), detail=promo["detail"], updated_at=now,
                          start_at=_dt(promo.get("start")), end_at=_dt(promo.get("end"))))
        s.commit()


def _dt(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, timezone.utc)
    dt = datetime.fromisoformat(v)
    return dt if dt.tzinfo else dt.replace(tzinfo=WIB)  # tanpa zona berarti jam toko


def _price(v: str) -> float:
    """Harga dari ERP: "59000", "59000.50", maupun format Indonesia "59.000" (bukan Rp59)."""
    return _to_float(v.strip(), False)


def load_erp_csv(sm, path: Path) -> int:
    n = 0
    now = utcnow()
    with path.open(newline="", encoding="utf-8-sig") as f, sm() as s:
        for row in csv.DictReader(f):
            item_id = int(row["item_id"])
            p = s.get(Product, item_id) or Product(item_id=item_id, name=row["name"], source="erp")
            p.name = row.get("name") or p.name
            p.updated_at = now
            s.merge(p)
            s.merge(Variant(model_id=int(row["model_id"]), item_id=item_id, name=row.get("variant", ""),
                            price=_price(row["price"]),
                            original_price=_price(row["original_price"]) if row.get("original_price") else None,
                            stock=int(row["stock"]), updated_at=now))
            n += 1
        s.commit()
    return n


async def sync_from_shopee(sm, client, disabled: frozenset[int] = frozenset()) -> int:
    """Tarik seluruh produk aktif + varian + voucher dari Shopee. `disabled`: produk yang dimatikan admin."""
    now = utcnow()
    item_ids: list[int] = []
    offset = 0
    while True:
        resp = await client.get_item_list(offset=offset)
        item_ids += [it["item_id"] for it in resp.get("item", [])]
        if not resp.get("has_next_page"):
            break
        nxt = resp.get("next_offset") or offset + 100
        if nxt <= offset:
            break  # halaman tidak maju: jangan berputar selamanya
        offset = nxt

    count = 0
    for i in range(0, len(item_ids), 50):
        info = await client.get_item_base_info(item_ids[i : i + 50])
        for it in info.get("item_list", []):
            models = await client.get_model_list(it["item_id"]) if it.get("has_model") else {}
            with sm() as s:
                p = s.get(Product, it["item_id"]) or Product(item_id=it["item_id"], name=it["item_name"])
                p.name = it["item_name"]
                p.description = it.get("description", "") or ""
                p.updated_at = now
                p.source = "shopee"
                p.active = it["item_id"] not in disabled  # jangan aktif sesaat di tengah sinkron
                s.merge(p)
                seen_models = [m["model_id"] for m in models.get("model", [])] or [it["item_id"]]
                # Varian yang sudah dihapus di Shopee tidak boleh tetap dibacakan.
                s.execute(delete(Variant).where(Variant.item_id == it["item_id"], Variant.model_id.not_in(seen_models)))
                if models.get("model"):
                    var_names = _variant_names(models)
                    for m in models["model"]:
                        pi = (m.get("price_info") or [{}])[0]
                        stock = _stock(m.get("stock_info_v2"))
                        s.merge(Variant(model_id=m["model_id"], item_id=it["item_id"],
                                        name=var_names.get(m["model_id"], ""),
                                        price=pi.get("current_price", 0), original_price=pi.get("original_price"),
                                        stock=stock, updated_at=now))
                else:
                    pi = (it.get("price_info") or [{}])[0]
                    s.merge(Variant(model_id=it["item_id"], item_id=it["item_id"], name="",
                                    price=pi.get("current_price", 0), original_price=pi.get("original_price"),
                                    stock=_stock(it.get("stock_info_v2")), updated_at=now))
                s.commit()
            count += 1

    # Produk yang tidak lagi aktif di Shopee (diturunkan atau dihapus) berhenti dirotasi dan dijelaskan.
    with sm() as s:
        s.execute(update(Product).where(Product.source == "shopee", Product.item_id.not_in(item_ids or [-1]))
                  .values(active=False))
        s.commit()

    try:
        vresp = await client.get_voucher_list()
        with sm() as s:
            # Voucher yang dihentikan lebih awal oleh penjual tidak boleh terus diumumkan.
            live_ids = [f"voucher-{v['voucher_id']}" for v in vresp.get("voucher_list", [])]
            s.execute(delete(Promo).where(Promo.id.like("voucher-%"), Promo.id.not_in(live_ids or ["-"])))
            for v in vresp.get("voucher_list", []):
                if v.get("reward_type") == 1 or v.get("discount_amount"):
                    detail = f"potongan {rupiah(v.get('discount_amount', 0))}"
                else:
                    detail = f"diskon {v.get('percentage', 0)}%"
                if v.get("min_basket_price"):
                    detail += f" untuk belanja minimal {rupiah(v['min_basket_price'])}"
                s.merge(Promo(id=f"voucher-{v['voucher_id']}", kind="voucher", name=v.get("voucher_name", "Voucher"),
                              code=v.get("voucher_code"), detail=detail, updated_at=now,
                              start_at=_dt(v.get("start_time")), end_at=_dt(v.get("end_time"))))
            s.commit()
    except Exception as e:  # voucher opsional; jangan gagalkan sinkron produk
        log.warning("Gagal sinkron voucher: %s", e)
    return count


def _variant_names(models: dict) -> dict[int, str]:
    tiers = models.get("tier_variation") or []
    out = {}
    for m in models.get("model", []):
        idx = m.get("tier_index") or []
        parts = []
        for t, i in zip(tiers, idx):
            opts = t.get("option_list") or []
            if i < len(opts):
                parts.append(opts[i].get("option", ""))
        out[m["model_id"]] = " ".join(p for p in parts if p)
    return out


def _stock(info) -> int:
    try:
        return int(info["summary_info"]["total_available_stock"])
    except (KeyError, TypeError):
        return 0


class KbSyncJob:
    """Sinkron penuh tiap `interval` detik; stok produk yang sedang dibahas lebih sering."""

    def __init__(self, sm, settings, shopee_client=None):
        self.sm, self.s, self.client = sm, settings, shopee_client
        self.last_ok: datetime | None = None
        self.last_error: str | None = None

    async def run_once(self) -> None:
        try:
            manual = self.s.data_dir / "kb_manual.json"
            if self.client is not None:
                off = frozenset(int(k) for k, v in (read_manual(manual).get("products") or {}).items()
                                if v.get("active") is False)
                await sync_from_shopee(self.sm, self.client, off)
            if self.s.erp_csv_path:
                load_erp_csv(self.sm, Path(self.s.erp_csv_path))
            load_manual(self.sm, manual)
            self.last_ok, self.last_error = utcnow(), None
        except Exception as e:
            self.last_error = err_text(e)
            log.exception("Sinkron KB gagal")

    async def run_forever(self) -> None:
        while True:
            await self.run_once()
            await asyncio.sleep(self.s.kb_sync_interval)

    async def refresh_item(self, item_id: int) -> None:
        """Perbarui harga & stok satu produk (dipanggil untuk produk yang sedang disorot)."""
        if self.client is None or self.s.erp_csv_path:
            return  # dengan ERP, stok ERP yang berlaku; jangan ditimpa stok Shopee di sela sinkron
        try:
            models = await self.client.get_model_list(item_id)
            rows = models.get("model") or []
            if not rows:  # produk tanpa varian: harga dan stoknya ada di info dasar
                info = await self.client.get_item_base_info([item_id])
                rows = [{**it, "model_id": it["item_id"]} for it in info.get("item_list", []) if not it.get("has_model")]
            now = utcnow()
            with self.sm() as s:
                for m in rows:
                    v = s.get(Variant, m["model_id"])
                    if v:
                        pi = (m.get("price_info") or [{}])[0]
                        v.price = pi.get("current_price", v.price)
                        v.stock = _stock(m.get("stock_info_v2"))
                        v.updated_at = now
                s.commit()
        except Exception as e:
            log.warning("Refresh stok %s gagal: %s", item_id, e)


def seed_demo_kb(sm) -> None:
    """Data contoh untuk demo lokal."""
    now = utcnow()
    with sm() as s:
        s.merge(Product(item_id=1001, name="Kaos Polos Premium Cotton 30s", aliases=["kaos", "kaos polos", "baju"],
                        description="Bahan cotton combed 30s, adem dan tidak menerawang. Tersedia hitam, putih, navy. "
                                    "Ukuran M, L, XL.", claims=["bahan adem dan menyerap keringat"], updated_at=now))
        for mid, name, price, stock in [(10011, "Hitam M", 59000, 25), (10012, "Hitam L", 59000, 4),
                                        (10013, "Putih L", 59000, 0), (10014, "Navy XL", 62000, 12)]:
            s.merge(Variant(model_id=mid, item_id=1001, name=name, price=price, original_price=79000, stock=stock,
                            updated_at=now))
        s.merge(Product(item_id=1002, name="Celana Chino Slim Fit", aliases=["chino", "celana"],
                        description="Celana chino stretch, potongan slim fit, ukuran 28 sampai 34.", claims=[],
                        updated_at=now))
        for mid, name, price, stock in [(10021, "Khaki 30", 149000, 8), (10022, "Hitam 32", 149000, 15)]:
            s.merge(Variant(model_id=mid, item_id=1002, name=name, price=price, original_price=199000, stock=stock,
                            updated_at=now))
        s.merge(Promo(id="demo-v1", kind="voucher", name="Voucher Live Malam", code="LIVEMALAM",
                      detail="potongan Rp10.000 untuk belanja minimal Rp100.000", updated_at=now))
        s.merge(Policy(key="retur", text="Retur bisa dalam 3 hari setelah barang diterima lewat fitur Pengembalian "
                                         "di Shopee, barang belum dicuci dan label masih terpasang.", updated_at=now))
        s.merge(Policy(key="ongkir", text="Ongkir dihitung otomatis oleh Shopee sesuai alamat; ada gratis ongkir "
                                          "sesuai ketentuan program Gratis Ongkir Shopee.", updated_at=now))
        s.merge(Policy(key="cod", text="Bisa COD (bayar di tempat) untuk alamat yang didukung Shopee.",
                       updated_at=now))
        s.commit()
