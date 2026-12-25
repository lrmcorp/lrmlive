"""Sinkron pesanan dan resi dari Shopee, plus penanganan notifikasi push.

Alur:
- Tiap ORDER_SYNC_INTERVAL detik: ambil pesanan yang berubah sejak sinkron terakhir (update_time), lalu detailnya.
- Pesanan yang sudah diatur pengirimannya tapi belum punya resi: ambil nomor resinya.
- Push kode 3 (status pesanan berubah) dan 4 (nomor resi keluar) langsung memperbarui pesanan itu,
  jadi tidak perlu menunggu putaran berikutnya.

Data pembeli disimpan seminimal mungkin: username saja. Alamat, nama penerima, dan telepon tidak diminta dari API.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import func, select

from ..db import Order, PushEvent, utcnow
from ..textutil import err_text

log = logging.getLogger(__name__)

MAX_WINDOW = 15 * 24 * 3600  # batas get_order_list
OVERLAP = 600  # tumpang tindih antar-putaran supaya perubahan di batas waktu tidak terlewat
# Resi baru ada setelah pengiriman diatur.
NEEDS_TRACKING = {"PROCESSED", "SHIPPED", "TO_CONFIRM_RECEIVE", "RETRY_SHIP"}
PUSH_ORDER_STATUS = 3
PUSH_TRACKING_NO = 4


def _ts(v) -> datetime | None:
    return datetime.fromtimestamp(int(v), timezone.utc) if v else None


def mark_event(sm, event_id: int | None, err: str | None) -> None:
    if not event_id:
        return
    with sm() as s:
        ev = s.get(PushEvent, event_id)
        if ev:
            ev.handled_at, ev.error = utcnow(), err
            s.commit()


def upsert_orders(sm, details: list[dict], shop_id: int | str | None = None) -> list[Order]:
    """Simpan hasil get_order_detail. Resi yang sudah tersimpan tidak dihapus."""
    now = utcnow()
    saved = []
    with sm() as s:
        for o in details:
            row = s.get(Order, o["order_sn"]) or Order(order_sn=o["order_sn"])
            row.create_time = _ts(o.get("create_time")) or row.create_time or now
            row.update_time = _ts(o.get("update_time")) or row.update_time
            row.pay_time = _ts(o.get("pay_time")) or row.pay_time
            row.ship_by_date = _ts(o.get("ship_by_date")) or row.ship_by_date
            row.total_amount = float(o.get("total_amount", row.total_amount or 0) or 0)
            row.status = o.get("order_status", row.status or "")
            row.raw_status, row.order_id, row.platform = row.status, o["order_sn"], "shopee"
            if shop_id:
                row.shop_id = str(shop_id)
            row.currency = o.get("currency", row.currency)
            row.cod = o.get("cod", row.cod)
            row.buyer_username = o.get("buyer_username", row.buyer_username)
            row.shipping_carrier = o.get("shipping_carrier", row.shipping_carrier)
            packages = o.get("package_list") or []
            if packages and packages[0].get("package_number"):
                row.package_number = packages[0]["package_number"]
            if "item_list" in o:
                row.items = [{"item_id": i.get("item_id"), "model_id": i.get("model_id"), "name": i.get("item_name", ""),
                              "variant": i.get("model_name", ""), "sku": i.get("model_sku") or i.get("item_sku") or "",
                              "qty": i.get("model_quantity_purchased", 0), "price": i.get("model_discounted_price")}
                             for i in o["item_list"]]
            row.synced_at = now
            s.add(row)
            saved.append(row)
        s.commit()
    return saved


class OrderSyncJob:
    def __init__(self, sm, client, interval: int = 300, lookback_days: int = 15):
        self.sm, self.client, self.interval = sm, client, interval
        self.lookback = min(lookback_days * 86400, MAX_WINDOW)
        self.last_to: int | None = None
        self.last_run: datetime | None = None
        self.last_error: str | None = None
        self.last_count = 0
        self.last_exc: Exception | None = None
        self._lock = asyncio.Lock()

    def connected(self) -> bool:
        return self.client is not None and self.client.tokens.load() is not None

    async def run_once(self) -> int:
        async with self._lock:
            try:
                n = await self._sync()
                self.last_error = self.last_exc = None
                self.last_count = n
                return n
            except Exception as e:  # noqa: BLE001 - dicatat dan ditampilkan di dashboard
                self.last_error, self.last_exc = err_text(e), e
                log.warning("Sinkron pesanan Shopee gagal: %s", e)
                return 0
            finally:
                self.last_run = utcnow()

    async def _sync(self) -> int:
        if not self.connected():
            raise RuntimeError("Toko Shopee belum dihubungkan")
        now = int(time.time())
        start = (self.last_to - OVERLAP) if self.last_to else now - self.lookback
        sns: list[str] = []
        while start < now:
            end = min(start + MAX_WINDOW, now)
            cursor = ""
            while True:
                resp = await self.client.get_order_list(start, end, cursor, field="update_time")
                sns += [o["order_sn"] for o in resp.get("order_list", [])]
                nxt = resp.get("next_cursor") or ""
                if not resp.get("more") or not nxt or nxt == cursor:  # kursor tidak maju: jangan berputar selamanya
                    break
                cursor = nxt
            start = end
        await self.refresh_orders(list(dict.fromkeys(sns)))
        await self.fill_tracking()
        self.last_to = now
        return len(sns)

    async def refresh_orders(self, sns: list[str]) -> None:
        for i in range(0, len(sns), 50):
            det = await self.client.get_order_detail(sns[i:i + 50])
            upsert_orders(self.sm, det.get("order_list", []), self.client.shop_id)

    async def fill_tracking(self, limit: int = 50) -> None:
        # Hanya pesanan Shopee milik toko ini: resi toko lain atau TikTok tidak bisa diminta lewat klien ini.
        with self.sm() as s:
            rows = list(s.scalars(select(Order).where(
                Order.status.in_(NEEDS_TRACKING),
                (Order.tracking_number.is_(None)) | (Order.tracking_number == ""),
                (Order.platform == "shopee") | Order.platform.is_(None),
                Order.shop_id == str(self.client.shop_id))
                .order_by(Order.update_time.desc()).limit(limit)))
        for row in rows:
            try:
                await self.fetch_tracking(row.order_sn, row.package_number)
            except Exception as e:  # satu resi gagal tidak boleh menggagalkan sinkron seluruh toko
                log.warning("resi %s belum bisa diambil: %s", row.order_sn, e)

    async def fetch_tracking(self, order_sn: str, package_number: str | None = None) -> str | None:
        resp = await self.client.get_tracking_number(order_sn, package_number)
        tn = (resp or {}).get("tracking_number") or None
        if tn:
            self._set_tracking(order_sn, tn)
        return tn

    def _set_tracking(self, order_sn: str, tracking_number: str) -> None:
        with self.sm() as s:
            row = s.get(Order, order_sn)
            if row:
                row.tracking_number = tracking_number
                s.commit()

    async def handle_push(self, event_id: int, code: int, data: dict) -> None:
        """Dipanggil di latar belakang setelah push disimpan. Kesalahan dicatat di baris push_event."""
        err = None
        try:
            sn = data.get("ordersn") or data.get("order_sn")
            if code == PUSH_ORDER_STATUS and sn:
                await self.refresh_orders([sn])
            elif code == PUSH_TRACKING_NO and sn:
                tn = data.get("tracking_no") or data.get("tracking_number")
                if tn:
                    self._set_tracking(sn, tn)
                else:
                    await self.fetch_tracking(sn, data.get("package_number"))
        except Exception as e:  # noqa: BLE001
            err = err_text(e)
            log.warning("Push %s gagal diproses: %s", code, e)
        mark_event(self.sm, event_id, err)

    async def run_forever(self) -> None:
        while True:
            if self.connected():
                await self.run_once()
            await asyncio.sleep(self.interval)

    def status(self) -> dict:
        with self.sm() as s:
            counts = dict(s.execute(select(Order.status, func.count()).group_by(Order.status)).all())
        return {"last_run": self.last_run.isoformat() if self.last_run else None, "last_error": self.last_error,
                "last_count": self.last_count, "counts": counts, "interval_sec": self.interval}
