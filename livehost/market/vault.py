"""Penyimpanan toko dan token per toko di database, terenkripsi (aturan 7).

Token disimpan sebagai JSON terenkripsi Fernet di kolom market_shop.token_enc. Kunci enkripsi (TOKEN_ENC_KEY)
berasal dari secret server; tanpa kunci itu isi kolom tidak bisa dibaca, termasuk dari cadangan database.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select

from ..db import MarketShop, as_utc, utcnow

log = logging.getLogger(__name__)

CONNECTED = "terhubung"
NEEDS_LOGIN = "perlu_login"
DISCONNECTED = "diputus"
EXPIRING = "Izin toko berakhir dalam 7 hari"  # awalan peringatan; bertahan sampai toko dihubungkan ulang


class ShopVault:
    def __init__(self, sm, key: str | None):
        if not key:
            raise RuntimeError("TOKEN_ENC_KEY belum di-set; token toko tidak boleh disimpan tanpa enkripsi")
        self.sm = sm
        self.fernet = Fernet(key.encode())

    # Token
    def _enc(self, tokens: dict) -> str:
        return self.fernet.encrypt(json.dumps(tokens).encode()).decode()

    def _dec(self, blob: str | None) -> dict | None:
        if not blob:
            return None
        try:
            return json.loads(self.fernet.decrypt(blob.encode()))
        except InvalidToken:
            log.error("Token toko tidak bisa dibuka: TOKEN_ENC_KEY berbeda dari saat token disimpan")
            return None

    def get(self, platform: str, shop_id: str | int) -> MarketShop | None:
        with self.sm() as s:
            return s.scalars(select(MarketShop).where(MarketShop.platform == platform,
                                                      MarketShop.shop_id == str(shop_id))).first()

    def tokens(self, platform: str, shop_id: str | int) -> dict | None:
        row = self.get(platform, shop_id)
        if row is None or row.status == DISCONNECTED:
            return None
        return self._dec(row.token_enc)

    def save_shop(self, platform: str, shop_id: str | int, tokens: dict, expire_at: float | None = None,
                  by: str | None = None, **meta) -> MarketShop:
        """Simpan atau perbarui toko setelah login. Toko yang pernah diputus jadi terhubung lagi."""
        with self.sm() as s:
            row = s.scalars(select(MarketShop).where(MarketShop.platform == platform,
                                                     MarketShop.shop_id == str(shop_id))).first()
            if row is None:
                row = MarketShop(platform=platform, shop_id=str(shop_id), name="", connected_at=utcnow())
                s.add(row)
            elif row.status != CONNECTED:
                row.connected_at = utcnow()
            row.token_enc = self._enc(tokens)
            row.access_expire_at = expire_at
            row.status, row.last_error = CONNECTED, None
            if by:
                row.connected_by = by
            for k, v in meta.items():
                if v is not None:
                    setattr(row, k, v)
            s.commit()
            return row

    def update_tokens(self, platform: str, shop_id: str | int, tokens: dict, expire_at: float | None) -> None:
        with self.sm() as s:
            row = s.scalars(select(MarketShop).where(MarketShop.platform == platform,
                                                     MarketShop.shop_id == str(shop_id))).first()
            if row is not None:
                row.token_enc, row.access_expire_at = self._enc(tokens), expire_at
                s.commit()

    def update_seller_tokens(self, platform: str, seller_id: str, tokens: dict, expire_at: float | None) -> None:
        """TikTok: semua toko dari satu login penjual memakai token yang sama."""
        with self.sm() as s:
            for row in s.scalars(select(MarketShop).where(MarketShop.platform == platform,
                                                          MarketShop.seller_id == seller_id)):
                if row.status != DISCONNECTED:
                    row.token_enc, row.access_expire_at = self._enc(tokens), expire_at
            s.commit()

    # Status
    def shops(self, platform: str | None = None, include_disconnected: bool = False) -> list[MarketShop]:
        with self.sm() as s:
            stmt = select(MarketShop)
            if platform:
                stmt = stmt.where(MarketShop.platform == platform)
            if not include_disconnected:
                stmt = stmt.where(MarketShop.status != DISCONNECTED)
            return list(s.scalars(stmt.order_by(MarketShop.connected_at, MarketShop.id)))

    def by_id(self, row_id: int) -> MarketShop | None:
        with self.sm() as s:
            return s.get(MarketShop, row_id)

    def set_status(self, platform: str, shop_id: str | int, status: str, error: str | None = None) -> None:
        with self.sm() as s:
            row = s.scalars(select(MarketShop).where(MarketShop.platform == platform,
                                                     MarketShop.shop_id == str(shop_id))).first()
            if row is None or (row.status == DISCONNECTED and status == NEEDS_LOGIN):
                return  # toko yang sudah diputus pemilik tidak muncul lagi karena push atau sinkron yang terlambat
            row.status, row.last_error = status, error
            if status == DISCONNECTED:
                row.token_enc, row.access_expire_at = None, None  # token dibuang, bukan sekadar disembunyikan
            s.commit()

    def record_sync(self, platform: str, shop_id: str | int, count: int, error: str | None,
                    window: int | None = None) -> None:
        """window: detik ke belakang yang pasti lengkap setelah sinkron ini berhasil."""
        with self.sm() as s:
            row = s.scalars(select(MarketShop).where(MarketShop.platform == platform,
                                                     MarketShop.shop_id == str(shop_id))).first()
            if row is None or row.status == DISCONNECTED:
                return
            now = utcnow()
            if window:
                floor = now - timedelta(seconds=window)
                gap = row.last_sync_at is not None and as_utc(row.last_sync_at) < floor  # lama terputus: ada yang bolong
                if row.history_from is None or gap:
                    row.history_from = floor
            row.last_sync_at = now
            if error is not None or not (row.last_error or "").startswith(EXPIRING):
                row.last_error = error
            if error is None:
                row.last_sync_count = count
            s.commit()

    def import_legacy_file(self, path: Path, fallback_shop_id: int) -> bool:
        """Pindahkan token Shopee lama (file data/secrets/shop_tokens.enc, satu toko) ke database, sekali saja."""
        if not path.exists():
            return False
        try:
            data = json.loads(self.fernet.decrypt(path.read_bytes()))
        except (InvalidToken, ValueError):
            log.warning("File token lama %s tidak bisa dibuka; dilewati", path)
            return False
        sid = int(data.get("shop_id") or fallback_shop_id or 0)
        if sid and self.get("shopee", sid) is None:
            self.save_shop("shopee", sid, {"access_token": data["access_token"],
                                           "refresh_token": data["refresh_token"]},
                           expire_at=float(data["expire_at"]), by="migrasi")
            log.info("Token Shopee lama untuk toko %s dipindah ke database", sid)
        path.rename(path.with_name(path.name + ".dipindah"))
        return True
