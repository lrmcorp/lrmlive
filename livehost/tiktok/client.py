"""Klien TikTok Shop Partner API.

Sumber: panduan integrasi tim (bagian TikTok Shop, sudah dicocokkan dengan dokumentasi resmi di
partner.tiktokshop.com). Ringkasnya:

- Login penjual: https://services.tiktokshop.com/open/authorize?service_id=...&state=... lalu TikTok mengalihkan ke
  redirect URL app dengan ?code=...&state=... (code berlaku 30 menit, sekali pakai).
- Token: GET https://auth.tiktok-shops.com/api/v2/token/get (grant_type=authorized_code) dan
  /api/v2/token/refresh (grant_type=refresh_token). Satu token berlaku untuk semua toko penjual itu.
- Panggilan API: query app_key, timestamp (detik), sign, dan shop_cipher untuk API tingkat toko;
  header x-tts-access-token.
- sign = HMAC-SHA256(app_secret, app_secret + path + param urut (tanpa sign dan access_token) + body + app_secret).
- Webhook: header Authorization = HMAC-SHA256(app_secret, app_key + body mentah), hex.

Versi endpoint pesanan, stok, dan harga (202309) di panduan masih bertanda "cek versi": cocokkan dengan dokumen resmi
sebelum go-live (lihat deploy/DEPLOY.md).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from urllib.parse import urlencode

import httpx

log = logging.getLogger(__name__)

AUTHORIZE_URL = "https://services.tiktokshop.com/open/authorize"
AUTH_BASE = "https://auth.tiktok-shops.com"
API_BASE = "https://open-api.tiktokglobalshop.com"


class TikTokError(RuntimeError):
    def __init__(self, path: str, code, message: str):
        super().__init__(f"{path}: {code} {message}")
        self.path, self.code, self.message = path, code, message


def sign(path: str, params: dict, body: str, app_secret: str) -> str:
    keys = sorted(k for k in params if k not in ("sign", "access_token"))
    base = path + "".join(f"{k}{params[k]}" for k in keys) + (body or "")
    wrapped = f"{app_secret}{base}{app_secret}"
    return hmac.new(app_secret.encode(), wrapped.encode(), hashlib.sha256).hexdigest()


def verify_webhook(app_key: str, app_secret: str, body: bytes, authorization: str | None) -> bool:
    if not authorization or not app_secret:
        return False
    good = hmac.new(app_secret.encode(), app_key.encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(good.encode(), authorization.strip().lower().encode())


def _json(r: httpx.Response, path: str) -> dict:
    """Isi JSON, atau TikTokError yang jelas saat server membalas halaman error (502 HTML, misalnya)."""
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise TikTokError(path, f"http_{r.status_code}", "balasan server tidak bisa dibaca, coba lagi nanti")
    return data


class TikTokApp:
    """App TikTok Shop yang melayani banyak toko. Token per penjual disimpan terenkripsi di ShopVault."""

    def __init__(self, app_key: str, app_secret: str, service_id: str, vault, api_base: str = API_BASE,
                 auth_base: str = AUTH_BASE, authorize_url: str = AUTHORIZE_URL, timeout: float = 10.0):
        if not app_secret:
            raise RuntimeError("TIKTOK_APP_SECRET belum di-set")
        self.app_key, self._secret, self.service_id, self.vault = app_key, app_secret, service_id, vault
        self.api_base, self.auth_base = api_base.rstrip("/"), auth_base.rstrip("/")
        self.authorize_base = authorize_url
        self.http = httpx.AsyncClient(timeout=timeout)
        self._locks: dict[str, asyncio.Lock] = {}

    async def aclose(self) -> None:
        await self.http.aclose()

    def verify_webhook(self, body: bytes, authorization: str | None) -> bool:
        return verify_webhook(self.app_key, self._secret, body, authorization)

    def authorize_url(self, state: str) -> str:
        return f"{self.authorize_base}?{urlencode({'service_id': self.service_id, 'state': state})}"

    # Token
    async def _token_request(self, path: str, params: dict) -> dict:
        r = await self.http.get(f"{self.auth_base}{path}", params={"app_key": self.app_key,
                                                                   "app_secret": self._secret, **params})
        data = _json(r, path)
        if data.get("code") not in (0, "0"):
            raise TikTokError(path, data.get("code"), data.get("message", ""))
        return data["data"]

    @staticmethod
    def _pack(d: dict) -> tuple[dict, float]:
        # access_token_expire_in dari TikTok berupa epoch detik saat token habis, bukan durasi.
        exp = float(d.get("access_token_expire_in") or 0)
        if exp and exp < 10 ** 9:  # jaga-jaga kalau ternyata durasi
            exp += time.time()
        return ({"access_token": d["access_token"], "refresh_token": d["refresh_token"], "expire_at": exp,
                 "refresh_expire_at": d.get("refresh_token_expire_in")}, exp)

    async def connect(self, code: str, by: str | None = None) -> list[str]:
        """Tukar code dari callback dengan token, lalu simpan semua toko yang diizinkan penjual. Mengembalikan
        daftar shop_id."""
        d = await self._token_request("/api/v2/token/get", {"auth_code": code, "grant_type": "authorized_code"})
        tokens, exp = self._pack(d)
        seller = d.get("open_id") or d.get("seller_name") or ""
        shops = await self._authorized_shops(tokens["access_token"])
        if not shops:
            raise RuntimeError("Akun TikTok ini belum punya toko yang mengizinkan app")
        ids = []
        for sh in shops:
            sid = str(sh.get("id") or sh.get("shop_id"))
            self.vault.save_shop("tiktok", sid, tokens, expire_at=exp, by=by, seller_id=seller,
                                 cipher=sh.get("cipher"), name=sh.get("name") or d.get("seller_name") or None,
                                 region=sh.get("region") or d.get("seller_base_region") or None)
            ids.append(sid)
        return ids

    async def _authorized_shops(self, access_token: str) -> list[dict]:
        data = await self._call("GET", "/authorization/202309/shops", access_token)
        return data.get("shops") or []

    async def _access_token(self, shop_id: str) -> tuple[str, str]:
        """Token dan shop_cipher toko itu; token diperbarui 10 menit sebelum habis."""
        row = self.vault.get("tiktok", shop_id)
        t = self.vault.tokens("tiktok", shop_id)
        if row is None or not t:
            raise RuntimeError("Toko TikTok belum dihubungkan")
        if float(t.get("expire_at") or 0) - time.time() < 600:
            lock = self._locks.setdefault(row.seller_id or shop_id, asyncio.Lock())
            async with lock:
                t = self.vault.tokens("tiktok", shop_id) or t
                if float(t.get("expire_at") or 0) - time.time() < 600:
                    try:
                        d = await self._token_request("/api/v2/token/refresh", {"refresh_token": t["refresh_token"],
                                                                                "grant_type": "refresh_token"})
                    except TikTokError:
                        # Proses lain (serve dan run bisa jalan bersamaan) mungkin baru saja me-refresh.
                        new = self.vault.tokens("tiktok", shop_id)
                        if not new or new["refresh_token"] == t["refresh_token"]:
                            raise
                        return new["access_token"], row.cipher or ""
                    t, exp = self._pack(d)
                    if row.seller_id:
                        self.vault.update_seller_tokens("tiktok", row.seller_id, t, exp)
                    else:
                        self.vault.update_tokens("tiktok", shop_id, t, exp)
        return t["access_token"], row.cipher or ""

    async def _call(self, method: str, path: str, access_token: str, params: dict | None = None,
                    body: dict | None = None, cipher: str | None = None) -> dict:
        q = {"app_key": self.app_key, "timestamp": int(time.time()), **(params or {})}
        if cipher:
            q["shop_cipher"] = cipher
        raw = json.dumps(body, separators=(",", ":")) if body is not None else ""
        q["sign"] = sign(path, q, raw, self._secret)
        headers = {"x-tts-access-token": access_token, "content-type": "application/json"}
        r = await self.http.request(method, f"{self.api_base}{path}", params=q, headers=headers,
                                    content=raw.encode() if raw else None)
        data = _json(r, path)
        if data.get("code") not in (0, "0"):
            raise TikTokError(path, data.get("code"), data.get("message", ""))
        return data.get("data") or {}

    async def call(self, shop_id: str, method: str, path: str, params: dict | None = None,
                   body: dict | None = None) -> dict:
        token, cipher = await self._access_token(shop_id)
        return await self._call(method, path, token, params, body, cipher)

    # Pesanan
    async def search_orders(self, shop_id: str, update_from: int, update_to: int, page_token: str = "",
                            page_size: int = 50, field: str = "update_time") -> dict:
        """field: update_time | create_time."""
        params = {"page_size": page_size, "sort_field": field, "sort_order": "ASC"}
        if page_token:
            params["page_token"] = page_token
        return await self.call(shop_id, "POST", "/order/202309/orders/search", params,
                               {f"{field}_ge": int(update_from), f"{field}_lt": int(update_to)})

    async def get_orders(self, shop_id: str, ids: list[str]) -> list[dict]:
        data = await self.call(shop_id, "GET", "/order/202309/orders", {"ids": ",".join(ids)})
        return data.get("orders") or []

    # Atur pengiriman, resi, dan rincian dana
    async def ship_package(self, shop_id: str, package_id: str, method: str) -> dict:
        """method: PICKUP | DROP_OFF."""
        return await self.call(shop_id, "POST", f"/fulfillment/202309/packages/{package_id}/ship",
                               body={"handover_method": method})

    async def shipping_label(self, shop_id: str, package_id: str) -> dict:
        """{"doc_url": alamat PDF (berlaku 24 jam), "tracking_number": resi}."""
        return await self.call(shop_id, "GET", f"/fulfillment/202309/packages/{package_id}/shipping_documents",
                               {"document_type": "SHIPPING_LABEL", "document_size": "A6"})

    async def order_settlement(self, shop_id: str, order_id: str) -> dict:
        return await self.call(shop_id, "GET", f"/finance/202501/orders/{order_id}/statement_transactions")

    # Stok dan harga (belum dipakai dashboard; menunggu sumber stok internal)
    async def update_inventory(self, shop_id: str, product_id: str, skus: list[dict]) -> dict:
        return await self.call(shop_id, "POST", f"/product/202309/products/{product_id}/inventory/update",
                               body={"skus": skus})

    async def update_price(self, shop_id: str, product_id: str, skus: list[dict]) -> dict:
        return await self.call(shop_id, "POST", f"/product/202309/products/{product_id}/prices/update",
                               body={"skus": skus})
