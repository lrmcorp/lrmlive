"""Klien Shopee Open Platform v2.

Penandatanganan request (HMAC-SHA256) mengikuti skema v2:
  - API toko : base = partner_id + path + timestamp + access_token + shop_id
  - API publik/auth : base = partner_id + path + timestamp

Modul livestream (`/api/v2/livestream/*`) tersedia untuk region ID. Nama
endpoint diambil dari dokumentasi SDK komunitas yang menautkan ke dokumen
resmi; **nama parameter dan metode HTTP wajib dicocokkan dengan dokumen resmi
di open.shopee.com sebelum go-live** (lihat docs/tahap-2-shopee-api.md).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet

log = logging.getLogger(__name__)


class ShopeeError(RuntimeError):
    def __init__(self, path: str, error: str, message: str):
        super().__init__(f"{path}: {error} {message}")
        self.path, self.error, self.message = path, error, message


def sign(partner_key: str, *parts: Any) -> str:
    base = "".join(str(p) for p in parts)
    return hmac.new(partner_key.encode(), base.encode(), hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- Token terenkripsi (aturan 7)


@dataclass
class ShopTokens:
    access_token: str
    refresh_token: str
    expire_at: float  # epoch detik


class TokenStore:
    """Menyimpan token toko di disk dalam bentuk terenkripsi (Fernet/AES).

    Kunci enkripsi (`TOKEN_ENC_KEY`) berasal dari secret manager, tidak di repo.
    Buat kunci baru: `python -m livehost.main gen-key`.
    """

    def __init__(self, path: Path, key: str | None):
        if not key:
            raise RuntimeError("TOKEN_ENC_KEY belum di-set; token toko tidak boleh disimpan tanpa enkripsi")
        self.path = path
        self.fernet = Fernet(key.encode())

    def load(self) -> ShopTokens | None:
        if not self.path.exists():
            return None
        data = json.loads(self.fernet.decrypt(self.path.read_bytes()))
        return ShopTokens(**data)

    def save(self, tokens: ShopTokens) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(self.fernet.encrypt(json.dumps(tokens.__dict__).encode()))
        tmp.chmod(0o600)
        tmp.replace(self.path)


# ---------------------------------------------------------------- Klien


class ShopeeClient:
    def __init__(
        self,
        partner_id: int,
        partner_key: str,
        shop_id: int,
        token_store: TokenStore,
        base_url: str = "https://partner.shopeemobile.com",
        timeout: float = 5.0,
    ):
        if not partner_key:
            raise RuntimeError("SHOPEE_PARTNER_KEY belum di-set")
        self.partner_id = partner_id
        self._partner_key = partner_key
        self.shop_id = shop_id
        self.tokens = token_store
        self.base_url = base_url.rstrip("/")
        self.http = httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        await self.http.aclose()

    # ---- auth ----

    def auth_url(self, redirect: str) -> str:
        path = "/api/v2/shop/auth_partner"
        ts = int(time.time())
        s = sign(self._partner_key, self.partner_id, path, ts)
        q = urlencode({"partner_id": self.partner_id, "timestamp": ts, "sign": s, "redirect": redirect})
        return f"{self.base_url}{path}?{q}"

    async def _public_post(self, path: str, body: dict) -> dict:
        ts = int(time.time())
        s = sign(self._partner_key, self.partner_id, path, ts)
        q = {"partner_id": self.partner_id, "timestamp": ts, "sign": s}
        r = await self.http.post(f"{self.base_url}{path}", params=q, json=body)
        data = r.json()
        if data.get("error"):
            raise ShopeeError(path, data.get("error", ""), data.get("message", ""))
        return data

    async def exchange_code(self, code: str) -> ShopTokens:
        data = await self._public_post(
            "/api/v2/auth/token/get", {"code": code, "shop_id": self.shop_id, "partner_id": self.partner_id}
        )
        tokens = ShopTokens(data["access_token"], data["refresh_token"], time.time() + int(data["expire_in"]))
        self.tokens.save(tokens)
        return tokens

    async def refresh(self) -> ShopTokens:
        current = self.tokens.load()
        if not current:
            raise RuntimeError("Toko belum diotorisasi. Jalankan: python -m livehost.main shopee-auth-url")
        data = await self._public_post(
            "/api/v2/auth/access_token/get",
            {"refresh_token": current.refresh_token, "shop_id": self.shop_id, "partner_id": self.partner_id},
        )
        tokens = ShopTokens(data["access_token"], data["refresh_token"], time.time() + int(data["expire_in"]))
        self.tokens.save(tokens)
        return tokens

    async def _access_token(self) -> str:
        t = self.tokens.load()
        if not t:
            raise RuntimeError("Toko belum diotorisasi")
        if t.expire_at - time.time() < 300:  # refresh 5 menit sebelum habis
            t = await self.refresh()
        return t.access_token

    # ---- panggilan API toko ----

    async def call(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        token = await self._access_token()
        ts = int(time.time())
        s = sign(self._partner_key, self.partner_id, path, ts, token, self.shop_id)
        q = {"partner_id": self.partner_id, "timestamp": ts, "access_token": token, "shop_id": self.shop_id, "sign": s}
        if params:
            q.update({k: (",".join(map(str, v)) if isinstance(v, (list, tuple)) else v) for k, v in params.items()})
        url = f"{self.base_url}{path}"
        r = await (self.http.get(url, params=q) if method == "GET" else self.http.post(url, params=q, json=body or {}))
        data = r.json()
        if data.get("error"):
            raise ShopeeError(path, data.get("error", ""), data.get("message", ""))
        return data.get("response", data)

    # ---- produk / promo / logistik (basis pengetahuan) ----

    async def get_item_list(self, offset: int = 0, page_size: int = 100) -> dict:
        return await self.call(
            "GET", "/api/v2/product/get_item_list",
            {"offset": offset, "page_size": page_size, "item_status": "NORMAL"},
        )

    async def get_item_base_info(self, item_ids: list[int]) -> dict:
        return await self.call("GET", "/api/v2/product/get_item_base_info", {"item_id_list": item_ids})

    async def get_model_list(self, item_id: int) -> dict:
        return await self.call("GET", "/api/v2/product/get_model_list", {"item_id": item_id})

    async def get_voucher_list(self, page_no: int = 1, page_size: int = 100) -> dict:
        return await self.call(
            "GET", "/api/v2/voucher/get_voucher_list",
            {"status": "ongoing", "page_no": page_no, "page_size": page_size},
        )

    async def get_order_list(self, time_from: int, time_to: int, cursor: str = "") -> dict:
        return await self.call(
            "GET", "/api/v2/order/get_order_list",
            {"time_range_field": "create_time", "time_from": time_from, "time_to": time_to,
             "page_size": 100, "cursor": cursor},
        )

    async def get_order_detail(self, order_sns: list[str]) -> dict:
        return await self.call(
            "GET", "/api/v2/order/get_order_detail",
            {"order_sn_list": order_sns, "response_optional_fields": "total_amount,order_status"},
        )

    # ---- livestream ----

    async def upload_image(self, path: Path) -> str:
        """Unggah cover; kembalikan URL gambar (wajib untuk create_session)."""
        token = await self._access_token()
        api = "/api/v2/livestream/upload_image"
        ts = int(time.time())
        s = sign(self._partner_key, self.partner_id, api, ts, token, self.shop_id)
        q = {"partner_id": self.partner_id, "timestamp": ts, "access_token": token, "shop_id": self.shop_id, "sign": s}
        with path.open("rb") as f:
            r = await self.http.post(f"{self.base_url}{api}", params=q, files={"image": f})
        data = r.json()
        if data.get("error"):
            raise ShopeeError(api, data["error"], data.get("message", ""))
        return data["response"]["image_url"]

    async def create_session(self, title: str, cover_image_url: str, description: str, is_test: bool) -> int:
        resp = await self.call(
            "POST", "/api/v2/livestream/create_session",
            body={"title": title[:200], "cover_image_url": cover_image_url,
                  "description": description, "is_test": is_test},
        )
        return int(resp["session_id"])

    async def get_session_detail(self, session_id: int) -> dict:
        return await self.call("GET", "/api/v2/livestream/get_session_detail", {"session_id": session_id})

    async def start_session(self, session_id: int, domain_id: int) -> dict:
        return await self.call("POST", "/api/v2/livestream/start_session",
                               body={"session_id": session_id, "domain_id": domain_id})

    async def end_session(self, session_id: int) -> dict:
        return await self.call("POST", "/api/v2/livestream/end_session", body={"session_id": session_id})

    async def get_latest_comments(self, session_id: int, offset: int = 0, page_size: int = 50) -> list[dict]:
        resp = await self.call(
            "GET", "/api/v2/livestream/get_latest_comment_list",
            {"session_id": session_id, "offset": offset, "page_size": page_size},
        )
        return resp.get("comment_list") or resp.get("list") or []

    async def post_comment(self, session_id: int, text: str) -> dict:
        return await self.call("POST", "/api/v2/livestream/post_comment",
                               body={"session_id": session_id, "comment": text})

    async def ban_user(self, session_id: int, user_id: int) -> dict:
        return await self.call("POST", "/api/v2/livestream/ban_user_comment",
                               body={"session_id": session_id, "ban_user_id": user_id})

    async def add_items(self, session_id: int, item_ids: list[int]) -> dict:
        return await self.call(
            "POST", "/api/v2/livestream/add_item_list",
            body={"session_id": session_id, "item_list": [{"item_id": i, "shop_id": self.shop_id} for i in item_ids]},
        )

    async def show_item(self, session_id: int, item_id: int) -> dict:
        return await self.call("POST", "/api/v2/livestream/update_show_item",
                               body={"session_id": session_id, "item_id": item_id, "shop_id": self.shop_id})

    async def get_session_metric(self, session_id: int) -> dict:
        return await self.call("GET", "/api/v2/livestream/get_session_metric", {"session_id": session_id})

    async def get_session_item_metric(self, session_id: int) -> dict:
        return await self.call("GET", "/api/v2/livestream/get_session_item_metric",
                               {"session_id": session_id, "offset": 0, "page_size": 100})


def push_address(stream: dict) -> str:
    """Gabungkan push_url + push_key menjadi alamat RTMP.

    Dokumentasi belum menjelaskan cara penggabungannya; asumsi umum RTMP:
    `<push_url>/<push_key>`. Cocokkan di akun uji (Tahap 2).
    """
    url, key = stream.get("push_url", ""), stream.get("push_key", "")
    if not key or key in url:
        return url
    return f"{url.rstrip('/')}/{key}"
