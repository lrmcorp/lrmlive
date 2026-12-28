"""Sinkron pesanan semua toko yang terhubung, Shopee dan TikTok Shop, dalam satu putaran.

Setiap toko punya penyinkron sendiri (OrderSyncJob untuk Shopee, TikTokOrderSync untuk TikTok), dibuat saat toko
pertama kali terlihat di database. Toko yang izinnya habis atau dicabut ditandai "perlu login ulang" dan dilewati
sampai pemilik menghubungkannya lagi dari dashboard.
"""

from __future__ import annotations

import asyncio
import logging
import re

from sqlalchemy import func, select

from ..db import Order, utcnow
from ..textutil import err_text
from ..shopee.client import ShopeeError
from ..shopee.orders import PUSH_ORDER_STATUS, PUSH_TRACKING_NO, OrderSyncJob, mark_event
from ..tiktok.client import TikTokError
from ..tiktok.orders import TikTokOrderSync
from .extras import Extras
from .resi import ResiDesk
from .vault import CONNECTED, DISCONNECTED, EXPIRING, NEEDS_LOGIN

log = logging.getLogger(__name__)

PUSH_AUTH_CANCELLED = 2
PUSH_AUTH_EXPIRING = 12
LOGIN_PATHS = ("/api/v2/auth/access_token/get", "/api/v2/token/refresh")


TRANSIENT = ("server", "busy", "inner", "internal", "limit", "too_many", "too many", "network", "timeout")


def needs_login(exc: Exception | None) -> bool:
    """Hanya penolakan izin di jalur token yang berarti harus login ulang; gangguan server sementara tidak."""
    if not isinstance(exc, (ShopeeError, TikTokError)) or exc.path not in LOGIN_PATHS:
        return False
    text = f"{getattr(exc, 'error', '')} {getattr(exc, 'code', '')} {exc.message}".lower()
    return not any(w in text for w in TRANSIENT) and not re.search(r"\brate\b", text)


class MarketSync:
    def __init__(self, sm, vault, shopee=None, tiktok=None, interval: int = 300):
        self.sm, self.vault, self.shopee, self.tiktok, self.interval = sm, vault, shopee, tiktok, interval
        self.jobs: dict[tuple[str, str], object] = {}
        self.last_run = None
        self._lock = asyncio.Lock()
        self.desk, self.extras = ResiDesk(sm, self), Extras(sm, self)

    def job(self, platform: str, shop_id: str):
        k = (platform, str(shop_id))
        if k not in self.jobs:
            if platform == "shopee" and self.shopee is not None:
                self.jobs[k] = OrderSyncJob(self.sm, self.shopee.client(int(shop_id)), self.interval)
            elif platform == "tiktok" and self.tiktok is not None:
                self.jobs[k] = TikTokOrderSync(self.sm, self.tiktok, str(shop_id))
            else:
                return None
        return self.jobs[k]

    async def run_once(self, platform: str | None = None, shop_id: str | None = None) -> int:
        async with self._lock:
            total = 0
            for row in self.vault.shops(platform):
                if row.status != CONNECTED or (shop_id and row.shop_id != str(shop_id)):
                    continue
                job = self.job(row.platform, row.shop_id)
                if job is None:
                    continue
                n = await job.run_once()
                total += n
                self.vault.record_sync(row.platform, row.shop_id, n, job.last_error,
                                       window=None if job.last_error else job.lookback)
                if needs_login(job.last_exc):
                    self.vault.set_status(row.platform, row.shop_id, NEEDS_LOGIN,
                                          "Izin toko habis atau dicabut. Hubungkan ulang dari dashboard.")
            self.last_run = utcnow()
            return total

    async def run_forever(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:  # noqa: BLE001 - gangguan database sesaat tidak boleh mematikan sinkron selamanya
                log.exception("Putaran sinkron pesanan gagal, dicoba lagi")
            await asyncio.sleep(self.interval)

    def disconnect(self, platform: str, shop_id: str) -> None:
        self.vault.set_status(platform, shop_id, DISCONNECTED)
        self.jobs.pop((platform, str(shop_id)), None)

    async def handle_shopee_push(self, event_id: int, code: int, shop_id, data: dict) -> None:
        if code in (PUSH_ORDER_STATUS, PUSH_TRACKING_NO) and shop_id:
            job = self.job("shopee", str(shop_id))
            if job is not None and self.vault.get("shopee", shop_id) is not None:
                await job.handle_push(event_id, code, data)
                return
            mark_event(self.sm, event_id, "Toko ini belum terhubung di dashboard")
            return
        if code == PUSH_AUTH_CANCELLED and shop_id:
            self.vault.set_status("shopee", shop_id, NEEDS_LOGIN, "Izin dicabut dari Shopee. Hubungkan ulang.")
        elif code == PUSH_AUTH_EXPIRING and shop_id:
            row = self.vault.get("shopee", shop_id)
            if row is not None and row.status == CONNECTED:
                self.vault.record_sync("shopee", shop_id, row.last_sync_count or 0,
                                       f"{EXPIRING}. Pilih Hubungkan ulang untuk memperpanjang.")
        mark_event(self.sm, event_id, None)

    async def handle_tiktok_webhook(self, event_id: int, shop_id: str | None, data: dict) -> None:
        err = None
        try:
            oid = data.get("order_id")
            if oid and shop_id and self.vault.get("tiktok", shop_id) is not None:
                job = self.job("tiktok", str(shop_id))
                if job is not None:
                    await job.refresh_orders([str(oid)])
        except Exception as e:  # noqa: BLE001
            err = err_text(e)
            log.warning("Webhook TikTok gagal diproses: %s", e)
        mark_event(self.sm, event_id, err)

    def status(self) -> dict:
        with self.sm() as s:
            counts = dict(s.execute(select(Order.status, func.count()).group_by(Order.status)).all())
        return {"last_run": self.last_run.isoformat() if self.last_run else None, "counts": counts,
                "interval_sec": self.interval}
