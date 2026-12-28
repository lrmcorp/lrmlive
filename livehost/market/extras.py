"""Data tambahan toko: rincian dana (untuk Laba), iklan, retur, stok, dan riwayat pesanan.

Terpisah dari MarketSync supaya gangguan atau izin yang kurang di sini tidak pernah menghambat sinkron pesanan.
Tiap jenis data punya jadwal sendiri; kesalahan terakhir disimpan di `errors` dan ditampilkan di halamannya.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from ..db import AdSpend, MarketShop, Order, ReturnRec, StockItem, as_utc, utcnow
from ..kb.sync import _stock
from ..shopee.client import ShopeeError
from ..shopee.orders import MAX_WINDOW, _ts, upsert_orders
from ..textutil import err_text
from ..tiktok.client import TikTokError
from ..tiktok.orders import upsert_tiktok_orders
from .vault import CONNECTED

log = logging.getLogger(__name__)
WIB = timezone(timedelta(hours=7))

EVERY = {"dana": 600, "iklan": 3600, "retur": 900, "stok": 6 * 3600}  # detik antar-putaran per toko
KINDS = {"shopee": ("dana", "iklan", "retur", "stok"), "tiktok": ("dana",)}
NOT_SALE = ("UNPAID", "CANCELLED")
# Potongan di rincian dana Shopee (v2.payment.get_escrow_detail_batch) dan namanya di dashboard.
FEES = {"commission_fee": "Biaya administrasi", "service_fee": "Biaya layanan", "seller_transaction_fee": "Biaya transaksi",
        "seller_order_processing_fee": "Biaya proses pesanan", "order_ams_commission_fee": "Komisi affiliate",
        "campaign_fee": "Biaya kampanye", "voucher_from_seller": "Voucher toko", "seller_coin_cash_back": "Koin cashback toko",
        "withholding_tax": "Pajak dipotong Shopee", "escrow_tax": "Pajak lintas negara",
        "delivery_seller_protection_fee_premium_amount": "Proteksi pengiriman",
        "shipping_seller_protection_fee_amount": "Proteksi pengiriman", "reverse_shipping_fee": "Ongkir retur",
        "final_return_to_seller_shipping_fee": "Ongkir retur",
        "ads_escrow_top_up_fee_or_technical_support_fee": "Isi saldo iklan dan biaya teknis"}
REFUNDS = ("seller_return_refund", "drc_adjustable_refund")


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def shopee_income(d: dict) -> dict | None:
    """Ringkas order_income: dana bersih, potongan per jenis, dan pengembalian dana ke pembeli."""
    inc = d.get("order_income") or {}
    if inc.get("escrow_amount") is None:
        return None
    fees: dict[str, float] = {}
    for k, name in FEES.items():
        if v := abs(_num(inc.get(k))):
            fees[name] = round(fees.get(name, 0) + v, 2)
    return {"net": _num(inc["escrow_amount"]), "fees": fees, "refund": round(sum(abs(_num(inc.get(k))) for k in REFUNDS), 2)}


def tiktok_income(d: dict) -> dict | None:
    """Hanya ada setelah TikTok mencairkan dana pesanan itu. Pendapatannya ikut disimpan sebagai angka penjualan."""
    if d.get("settlement_amount") in (None, "") or not (d.get("sku_transactions") or d.get("total_count")):
        return None
    fees = {"Biaya dan pajak TikTok": abs(_num(d.get("fee_and_tax_amount"))), "Ongkir ditanggung toko": abs(_num(d.get("shipping_cost_amount")))}
    return {"net": _num(d["settlement_amount"]), "fees": {k: v for k, v in fees.items() if v}, "refund": 0.0}


class Extras:
    def __init__(self, sm, market):
        self.sm, self.market = sm, market
        self.errors: dict[tuple[str, str, str], str] = {}
        self._next: dict[tuple[str, str, str], float] = {}
        self._locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self.backfill: dict | None = None  # {"running", "done", "total", "error", "since"}

    def shops(self, platform: str | None = None) -> list[MarketShop]:
        return [r for r in self.market.vault.shops(platform) if r.status == CONNECTED]

    async def refresh(self, kind: str, shop: MarketShop) -> bool:
        k = (kind, shop.platform, shop.shop_id)
        lock = self._locks.setdefault(k, asyncio.Lock())
        async with lock:
            self._next[k] = time.monotonic() + EVERY[kind]
            try:
                await getattr(self, f"_{kind}")(shop)
                self.errors.pop(k, None)
                return True
            except Exception as e:  # noqa: BLE001 - dicatat dan ditampilkan di halamannya
                self.errors[k] = self._why(e)
                log.warning("%s %s %s gagal: %s", kind, shop.platform, shop.shop_id, err_text(e))
                return False

    @staticmethod
    def _why(e: Exception) -> str:
        if isinstance(e, (ShopeeError, TikTokError)):
            t = f"{getattr(e, 'error', '')} {e.message}".lower()
            if any(w in t for w in ("permission", "no_permission", "scope", "not authorized", "access denied")):
                return "App belum punya izin untuk data ini. Tambahkan izinnya di console, lalu hubungkan ulang toko."
            return (e.message or getattr(e, "error", "") or "ditolak platform")[:200]
        return err_text(e)[:200]

    async def refresh_all(self, kind: str) -> dict:
        shops = [s for s in self.shops() if kind in KINDS[s.platform]]
        ok = await asyncio.gather(*(self.refresh(kind, s) for s in shops))
        return {"shops": len(shops), "ok": sum(ok), "errors": self.errors_for(kind)}

    def errors_for(self, kind: str) -> list[str]:
        names = {(r.platform, r.shop_id): r.name or r.shop_id for r in self.market.vault.shops()}
        return [f"{names[(p, sid)]}: {msg}" for (k, p, sid), msg in self.errors.items() if k == kind and (p, sid) in names]

    async def run_forever(self) -> None:
        while True:
            await asyncio.sleep(20)
            try:
                for shop in self.shops():
                    for kind in KINDS[shop.platform]:
                        if self._next.get((kind, shop.platform, shop.shop_id), 0) <= time.monotonic():
                            await self.refresh(kind, shop)
            except Exception:  # noqa: BLE001 - gangguan database sesaat tidak boleh mematikan putaran ini
                log.exception("Putaran data tambahan gagal, dicoba lagi")

    # Rincian dana per pesanan
    async def _dana(self, shop: MarketShop, limit: int = 400) -> None:
        with self.sm() as s:
            q = select(Order.order_sn, Order.order_id).where(
                Order.shop_id == shop.shop_id, Order.status.not_in(NOT_SALE),
                (Order.income_at.is_(None)) | (Order.income_at < Order.update_time)
                | (Order.income.is_(None) & (Order.income_at < utcnow() - timedelta(hours=12))))
            if shop.platform == "tiktok":
                q = q.where(Order.platform == "tiktok", Order.status.in_(("TO_CONFIRM_RECEIVE", "COMPLETED")))
            else:
                q = q.where((Order.platform == "shopee") | Order.platform.is_(None))
            rows = s.execute(q.order_by(Order.create_time.desc()).limit(limit if shop.platform == "shopee" else 60)).all()
        if shop.platform == "shopee":
            c = self.market.shopee.client(int(shop.shop_id))
            for i in range(0, len(rows), 20):
                part = [r[0] for r in rows[i:i + 20]]
                got = {d.get("order_sn"): shopee_income(d) for d in await c.get_escrow_batch(part)}
                self._save_income({sn: got.get(sn) for sn in part})
        else:
            for sn, oid in rows:
                self._save_income({sn: tiktok_income(await self.market.tiktok.order_settlement(shop.shop_id, oid))})

    def _save_income(self, got: dict[str, dict | None]) -> None:
        with self.sm() as s:
            for sn, inc in got.items():
                row = s.get(Order, sn)
                if row is not None:
                    row.income_at = utcnow()
                    if inc is not None:
                        row.income = inc
            s.commit()

    # Iklan
    async def _iklan(self, shop: MarketShop) -> None:
        today = datetime.now(WIB).date()
        with self.sm() as s:
            have = s.scalars(select(AdSpend.id).where(AdSpend.platform == "shopee", AdSpend.shop_id == shop.shop_id)
                             .limit(1)).first()
        # Pertama kali 90 hari ke belakang; berikutnya 8 hari, karena penjualan dari iklan masih bertambah selama 7 hari.
        start = today - timedelta(days=8 if have else 89)
        c = self.market.shopee.client(int(shop.shop_id))
        while start <= today:
            end = min(start + timedelta(days=28), today)
            rows = await c.get_ads_daily(start, end)
            with self.sm() as s:
                for r in rows:
                    d = datetime.strptime(r["date"], "%d-%m-%Y").date().isoformat()
                    row = s.scalars(select(AdSpend).where(AdSpend.platform == "shopee", AdSpend.shop_id == shop.shop_id,
                                                          AdSpend.day == d)).first() \
                        or AdSpend(platform="shopee", shop_id=shop.shop_id, day=d)
                    row.expense, row.gmv = _num(r.get("expense")), _num(r.get("broad_gmv"))
                    row.clicks, row.impressions = int(_num(r.get("clicks"))), int(_num(r.get("impression")))
                    row.orders = int(_num(r.get("broad_order")))
                    s.add(row)
                s.commit()
            start = end + timedelta(days=1)

    # Retur
    async def _retur(self, shop: MarketShop) -> None:
        now = int(time.time())
        c = self.market.shopee.client(int(shop.shop_id))
        with self.sm() as s:
            have = s.scalars(select(ReturnRec.return_sn).where(ReturnRec.shop_id == shop.shop_id).limit(1)).first()
        start = now - (MAX_WINDOW if have else 4 * MAX_WINDOW)
        while start < now:
            end, page = min(start + MAX_WINDOW, now), 0
            while True:
                r = await c.get_return_list(start, end, page)
                rows = r.get("return") or r.get("return_list") or []
                with self.sm() as s:
                    for x in rows:
                        row = s.get(ReturnRec, x["return_sn"]) or ReturnRec(return_sn=x["return_sn"])
                        row.platform, row.shop_id, row.order_id = "shopee", shop.shop_id, x.get("order_sn") or ""
                        row.status, row.refund_amount = x.get("status") or "", _num(x.get("refund_amount"))
                        row.reason = (x.get("text_reason") or x.get("reason") or "")[:200]
                        row.items = [{"name": i.get("name") or "", "sku": i.get("variation_sku") or i.get("item_sku") or "",
                                      "qty": int(_num(i.get("amount")))} for i in x.get("item") or []]
                        row.tracking_number = x.get("tracking_number") or None
                        row.create_time, row.updated_at = _ts(x.get("create_time")), utcnow()
                        row.due_date = _ts(x.get("return_seller_due_date") or x.get("due_date"))
                        s.add(row)
                    s.commit()
                if not r.get("more") or not rows:
                    break
                page += 1
            start = end

    # Stok
    async def _stok(self, shop: MarketShop) -> None:
        c = self.market.shopee.client(int(shop.shop_id))
        ids, offset = [], 0
        while True:
            r = await c.get_item_list(offset=offset)
            ids += [i["item_id"] for i in r.get("item") or []]
            nxt = r.get("next_offset")
            if not r.get("has_next_page") or not nxt or nxt <= offset:
                break
            offset = nxt
        out, sem = [], asyncio.Semaphore(4)

        def add(it, m, model_id, variant, sku):
            price = (m.get("price_info") or [{}])[0].get("current_price")
            out.append(StockItem(platform="shopee", shop_id=shop.shop_id, item_id=it["item_id"], model_id=model_id,
                                 name=(it.get("item_name") or "")[:300], variant=(variant or "")[:300],
                                 sku=(sku or "")[:320], stock=_stock(m.get("stock_info_v2")), price=price))

        async def one(it):
            if not it.get("has_model"):
                return add(it, it, 0, "", it.get("item_sku"))
            async with sem:
                models = (await c.get_model_list(it["item_id"])).get("model") or []
            for m in models:
                add(it, m, m["model_id"], m.get("model_name"), m.get("model_sku") or it.get("item_sku"))

        for i in range(0, len(ids), 50):
            info = await c.get_item_base_info(ids[i:i + 50])
            await asyncio.gather(*(one(it) for it in info.get("item_list") or []))
        with self.sm() as s:  # diganti sekaligus, supaya produk yang dihapus di Shopee ikut hilang
            s.execute(delete(StockItem).where(StockItem.platform == "shopee", StockItem.shop_id == shop.shop_id))
            s.add_all(out)
            s.commit()

    # Riwayat pesanan sebelum toko dihubungkan
    def coverage(self, platform: str | None = None, shop_id: str | None = None) -> datetime | None:
        """Pesanan sejak waktu ini lengkap untuk semua toko yang dipilih; None kalau ada toko yang belum pernah sinkron."""
        rows = [s for s in self.shops(platform) if not shop_id or s.shop_id == shop_id]
        if not rows or any(r.history_from is None for r in rows):
            return None
        return max(as_utc(r.history_from) for r in rows)

    async def run_backfill(self, days: int) -> None:
        """Ambil pesanan berdasarkan tanggal dibuat, mundur per 15 hari, untuk semua toko."""
        since = datetime.now(WIB).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
        todo = []
        for shop in self.shops():
            end = as_utc(shop.history_from) if shop.history_from else utcnow()
            while end > since:
                start = max(since, end - timedelta(seconds=MAX_WINDOW))
                todo.append((shop, start, end))
                end = start
        st = self.backfill = {"running": True, "done": 0, "total": len(todo), "error": None, "since": since.date().isoformat()}
        failed = set()
        try:
            for shop, start, end in todo:
                k = (shop.platform, shop.shop_id)
                if k not in failed:
                    try:
                        await (self._history_shopee if shop.platform == "shopee" else self._history_tiktok)(shop, start, end)
                        self._covered(shop.id, start)
                    except Exception as e:  # noqa: BLE001 - toko lain tetap lanjut
                        failed.add(k)
                        st["error"] = f"{shop.name or shop.shop_id}: {self._why(e)}"
                        log.warning("Riwayat %s gagal: %s", shop.shop_id, err_text(e))
                st["done"] += 1
        finally:
            st["running"] = False

    def _covered(self, row_id: int, start: datetime) -> None:
        with self.sm() as s:
            row = s.get(MarketShop, row_id)
            if row is not None and (row.history_from is None or as_utc(row.history_from) > start):
                row.history_from = start
                s.commit()

    async def _history_shopee(self, shop, start: datetime, end: datetime) -> None:
        c, cursor = self.market.shopee.client(int(shop.shop_id)), ""
        while True:
            r = await c.get_order_list(int(start.timestamp()), int(end.timestamp()), cursor, field="create_time")
            sns = [o["order_sn"] for o in r.get("order_list") or []]
            for i in range(0, len(sns), 50):
                det = await c.get_order_detail(sns[i:i + 50])
                upsert_orders(self.sm, det.get("order_list") or [], shop.shop_id)
            nxt = r.get("next_cursor") or ""
            if not r.get("more") or not nxt or nxt == cursor:
                return
            cursor = nxt

    async def _history_tiktok(self, shop, start: datetime, end: datetime) -> None:
        page = ""
        while True:
            d = await self.market.tiktok.search_orders(shop.shop_id, int(start.timestamp()), int(end.timestamp()), page,
                                                       field="create_time")
            upsert_tiktok_orders(self.sm, shop.shop_id, d.get("orders") or [])
            nxt = d.get("next_page_token") or ""
            if not nxt or nxt == page:
                return
            page = nxt
