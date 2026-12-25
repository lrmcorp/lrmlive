"""Sinkron pesanan TikTok Shop satu toko, disimpan ke tabel pesanan yang sama dengan Shopee.

Status TikTok dipetakan ke status yang dipakai dashboard (status Shopee), supaya filter dan hitungan "perlu dikirim"
berlaku untuk kedua platform. Status asli tetap disimpan di raw_status.
Data pembeli: TikTok tidak memberi username, jadi yang disimpan nama penerima saja. Alamat dan telepon tidak disimpan.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from ..db import Order, utcnow
from ..textutil import err_text

log = logging.getLogger(__name__)

OVERLAP = 600
STATUS = {"UNPAID": "UNPAID", "ON_HOLD": "ON_HOLD", "AWAITING_SHIPMENT": "READY_TO_SHIP",
          "PARTIALLY_SHIPPING": "READY_TO_SHIP", "AWAITING_COLLECTION": "PROCESSED", "IN_TRANSIT": "SHIPPED",
          "DELIVERED": "TO_CONFIRM_RECEIVE", "COMPLETED": "COMPLETED", "CANCELLED": "CANCELLED"}


def _ts(v) -> datetime | None:
    return datetime.fromtimestamp(int(v), timezone.utc) if v else None


def key(order_id: str) -> str:
    return f"tiktok:{order_id}"


def _items(lines: list[dict]) -> list[dict]:
    """TikTok memberi satu line item per unit; digabung per SKU."""
    out: dict[str, dict] = {}
    for li in lines:
        k = str(li.get("sku_id") or li.get("id"))
        if k not in out:
            price = li.get("sale_price")
            out[k] = {"item_id": li.get("product_id"), "model_id": li.get("sku_id"), "name": li.get("product_name", ""),
                      "variant": li.get("sku_name", ""), "sku": li.get("seller_sku") or "", "qty": 0,
                      "price": float(price) if price not in (None, "") else None}
        out[k]["qty"] += int(li.get("quantity") or 1)
    return list(out.values())


def upsert_tiktok_orders(sm, shop_id: str, orders: list[dict]) -> int:
    now = utcnow()
    with sm() as s:
        for o in orders:
            oid = str(o["id"])
            row = s.get(Order, key(oid)) or Order(order_sn=key(oid))
            lines = o.get("line_items") or []
            pay = o.get("payment") or {}
            raw = o.get("status") or row.raw_status or ""
            row.platform, row.shop_id, row.order_id, row.raw_status = "tiktok", str(shop_id), oid, raw
            row.status = STATUS.get(raw, raw)
            row.create_time = _ts(o.get("create_time")) or row.create_time or now
            row.update_time = _ts(o.get("update_time")) or row.update_time
            row.pay_time = _ts(o.get("paid_time")) or row.pay_time
            row.ship_by_date = _ts(o.get("rts_sla_time") or o.get("shipping_due_time")) or row.ship_by_date
            total = pay.get("total_amount")
            row.total_amount = float(total) if total not in (None, "") else (row.total_amount or 0.0)
            row.currency = pay.get("currency") or row.currency
            row.cod = o.get("is_cod", row.cod)
            # TikTok tidak memberi username pembeli; yang disimpan hanya nama penerima, tanpa alamat dan telepon.
            name = (o.get("recipient_address") or {}).get("name") or o.get("buyer_nickname")
            if name:
                row.buyer_username = str(name)[:120]
            first = lines[0] if lines else {}
            row.shipping_carrier = o.get("shipping_provider") or first.get("shipping_provider_name") \
                or row.shipping_carrier
            tn = o.get("tracking_number") or first.get("tracking_number")
            if tn:
                row.tracking_number = tn
            pk = (o.get("packages") or [{}])[0].get("id") or first.get("package_id")
            if pk:
                row.package_number = str(pk)
            if lines:
                row.items = _items(lines)
            row.synced_at = now
            s.add(row)
        s.commit()
    return len(orders)


class TikTokOrderSync:
    def __init__(self, sm, app, shop_id: str, lookback_days: int = 15):
        self.sm, self.app, self.shop_id = sm, app, str(shop_id)
        self.lookback = lookback_days * 86400
        self.last_to: int | None = None
        self.last_error: str | None = None
        self.last_exc: Exception | None = None
        self.last_count = 0
        self._lock = asyncio.Lock()

    async def run_once(self) -> int:
        async with self._lock:
            try:
                n = await self._sync()
                self.last_error = self.last_exc = None
                self.last_count = n
                return n
            except Exception as e:  # noqa: BLE001 - dicatat dan ditampilkan di dashboard
                self.last_error, self.last_exc = err_text(e), e
                log.warning("Sinkron pesanan TikTok %s gagal: %s", self.shop_id, e)
                return 0

    async def _sync(self) -> int:
        now = int(time.time())
        start = (self.last_to - OVERLAP) if self.last_to else now - self.lookback
        n, page = 0, ""
        while True:
            data = await self.app.search_orders(self.shop_id, start, now, page)
            n += upsert_tiktok_orders(self.sm, self.shop_id, data.get("orders") or [])
            nxt = data.get("next_page_token") or ""
            if not nxt or nxt == page:  # token yang sama terus berarti halaman tidak maju
                break
            page = nxt
        self.last_to = now
        return n

    async def refresh_orders(self, ids: list[str]) -> None:
        for i in range(0, len(ids), 50):
            upsert_tiktok_orders(self.sm, self.shop_id, await self.app.get_orders(self.shop_id, ids[i:i + 50]))
