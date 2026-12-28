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

import asyncio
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


def _json(r: httpx.Response, path: str) -> dict:
    """Isi JSON, atau ShopeeError yang jelas saat server membalas halaman error (502 HTML, misalnya)."""
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ShopeeError(path, f"http_{r.status_code}", "balasan server tidak bisa dibaca, coba lagi nanti")
    return data


def sign(partner_key: str, *parts: Any) -> str:
    base = "".join(str(p) for p in parts)
    return hmac.new(partner_key.encode(), base.encode(), hashlib.sha256).hexdigest()


# Token toko terenkripsi (aturan 7).
@dataclass
class ShopTokens:
    access_token: str
    refresh_token: str
    expire_at: float  # epoch detik
    shop_id: int = 0  # dari callback otorisasi; 0 = pakai SHOPEE_SHOP_ID


def verify_push(partner_key: str, url: str, body: bytes, authorization: str | None) -> bool:
    """Notifikasi push Shopee: Authorization = HMAC-SHA256(url + "|" + body mentah, push partner key), hex."""
    if not authorization or not partner_key:
        return False
    base = url.encode() + b"|" + body
    good = hmac.new(partner_key.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(good.encode(), authorization.strip().lower().encode())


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


_REFRESH_LOCKS: dict[int, asyncio.Lock] = {}


class DbTokenStore:
    """Token satu toko Shopee di database (ShopVault). shop_id 0 = toko live: SHOPEE_SHOP_ID kalau diisi di
    pengaturan, selain itu toko Shopee pertama yang terhubung."""

    def __init__(self, vault, shop_id: int = 0):
        self.vault, self.shop_id = vault, int(shop_id or 0)

    def _sid(self) -> int:
        # Toko live dikunci begitu dipilih: kalau tokonya perlu login ulang, live gagal dengan jelas
        # alih-alih diam-diam pindah ke toko lain (aturan 4: satu avatar satu toko).
        if not self.shop_id:
            rows = sorted(self.vault.shops("shopee"), key=lambda r: r.id)
            if rows:
                self.shop_id = int(rows[0].shop_id)
        return self.shop_id

    def load(self) -> ShopTokens | None:
        sid = self._sid()
        t = self.vault.tokens("shopee", sid) if sid else None
        if not t:
            return None
        return ShopTokens(t["access_token"], t["refresh_token"], float(t.get("expire_at") or 0), sid)

    def save(self, tokens: ShopTokens) -> None:
        from ..market.vault import DISCONNECTED

        sid = int(tokens.shop_id or self._sid())
        data = {"access_token": tokens.access_token, "refresh_token": tokens.refresh_token,
                "expire_at": tokens.expire_at}
        row = self.vault.get("shopee", sid)
        if row is None:
            self.vault.save_shop("shopee", sid, data, expire_at=tokens.expire_at)
        elif row.status != DISCONNECTED:
            # Refresh hanya mengganti token; toko yang baru saja diputus tidak boleh tersambung lagi.
            self.vault.update_tokens("shopee", sid, data, tokens.expire_at)


class ShopeeClient:
    def __init__(
        self,
        partner_id: int,
        partner_key: str,
        shop_id: int,
        token_store: TokenStore | DbTokenStore,
        base_url: str = "https://partner.shopeemobile.com",
        timeout: float = 5.0,
        http: httpx.AsyncClient | None = None,
    ):
        if not partner_key:
            raise RuntimeError("SHOPEE_PARTNER_KEY belum di-set")
        self.partner_id = partner_id
        self._partner_key = partner_key
        self._shop_id = shop_id
        self.tokens = token_store
        self.base_url = base_url.rstrip("/")
        self._own_http = http is None
        self.http = http or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        if self._own_http:
            await self.http.aclose()

    @property
    def shop_id(self) -> int:
        """SHOPEE_SHOP_ID kalau diisi, selain itu shop_id dari otorisasi terakhir."""
        if self._shop_id:
            return self._shop_id
        t = self.tokens.load()
        return t.shop_id if t else 0

    def verify_push(self, url: str, body: bytes, authorization: str | None) -> bool:
        return verify_push(self._partner_key, url, body, authorization)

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
        data = _json(r, path)
        if data.get("error"):
            raise ShopeeError(path, data.get("error", ""), data.get("message", ""))
        return data

    async def exchange_code(self, code: str, shop_id: int | None = None) -> ShopTokens:
        """Tukar code (sekali pakai, berlaku 10 menit) dengan token toko."""
        sid = int(shop_id or self.shop_id)
        if not sid:
            raise RuntimeError("shop_id tidak diketahui")
        data = await self._public_post(
            "/api/v2/auth/token/get", {"code": code, "shop_id": sid, "partner_id": self.partner_id}
        )
        tokens = ShopTokens(data["access_token"], data["refresh_token"], time.time() + int(data["expire_in"]), sid)
        self.tokens.save(tokens)
        return tokens

    async def refresh(self, force: bool = False, rejected: str | None = None) -> ShopTokens:
        """`rejected`: access_token yang baru ditolak Shopee. Kalau yang tersimpan sudah beda, cukup pakai itu."""
        current = self.tokens.load()
        if not current:
            raise RuntimeError("Toko belum diotorisasi. Jalankan: python -m livehost.main shopee-auth-url")
        sid = self._shop_id or current.shop_id
        # refresh_token sekali pakai: klien live, sinkron KB, dan sinkron pesanan tidak boleh refresh bersamaan.
        async with _REFRESH_LOCKS.setdefault(int(sid or 0), asyncio.Lock()):
            current = self.tokens.load() or current
            if rejected and current.access_token != rejected:
                return current
            if not force and current.expire_at - time.time() >= 300:
                return current  # klien lain sudah me-refresh selama kita menunggu
            return await self._refresh_now(current, sid)

    async def _refresh_now(self, current: ShopTokens, sid: int) -> ShopTokens:
        try:
            data = await self._public_post(
                "/api/v2/auth/access_token/get",
                {"refresh_token": current.refresh_token, "shop_id": sid, "partner_id": self.partner_id},
            )
        except ShopeeError:
            # Proses lain (serve dan run bisa jalan bersamaan) mungkin baru saja memakai refresh_token sekali pakai ini.
            new = self.tokens.load()
            if new and new.refresh_token != current.refresh_token:
                return new
            raise
        # refresh_token sekali pakai: simpan yang baru setiap kali.
        tokens = ShopTokens(data["access_token"], data["refresh_token"], time.time() + int(data["expire_in"]), sid)
        self.tokens.save(tokens)
        return tokens

    async def _access_token(self) -> str:
        t = self.tokens.load()
        if not t:
            raise RuntimeError("Toko belum diotorisasi")
        if t.expire_at - time.time() < 300:  # refresh 5 menit sebelum habis
            t = await self.refresh()
        return t.access_token

    async def call(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        used = await self._access_token()
        try:
            return await self._call(method, path, used, params, body)
        except ShopeeError as e:
            # Token bisa ditolak sebelum waktunya (ejaan Shopee: invalid_acceess_token): perbarui lalu ulang sekali.
            if not e.error.startswith("invalid_acce"):
                raise
            token = (await self.refresh(force=True, rejected=used)).access_token
            return await self._call(method, path, token, params, body)

    async def _call(self, method: str, path: str, token: str, params: dict | None, body: dict | None) -> dict:
        shop_id = self.shop_id
        ts = int(time.time())
        s = sign(self._partner_key, self.partner_id, path, ts, token, shop_id)
        q = {"partner_id": self.partner_id, "timestamp": ts, "access_token": token, "shop_id": shop_id, "sign": s}
        if params:
            q.update({k: (",".join(map(str, v)) if isinstance(v, (list, tuple)) else v) for k, v in params.items()})
        url = f"{self.base_url}{path}"
        r = await (self.http.get(url, params=q) if method == "GET" else self.http.post(url, params=q, json=body or {}))
        data = _json(r, path)
        if data.get("error"):
            raise ShopeeError(path, data.get("error", ""), data.get("message", ""))
        return data.get("response", data)

    async def get_shop_info(self) -> dict:
        return await self.call("GET", "/api/v2/shop/get_shop_info")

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

    # Pesanan dan pengiriman. Parameter dicocokkan dengan dokumen resmi v2 di open.shopee.com (Desember 2026).
    async def get_order_list(self, time_from: int, time_to: int, cursor: str = "",
                             field: str = "create_time") -> dict:
        """Rentang waktu maksimal 15 hari. field: create_time | update_time."""
        return await self.call(
            "GET", "/api/v2/order/get_order_list",
            {"time_range_field": field, "time_from": time_from, "time_to": time_to,
             "page_size": 100, "cursor": cursor, "response_optional_fields": "order_status"},
        )

    ORDER_FIELDS = "buyer_username,item_list,total_amount,shipping_carrier,pay_time,package_list"

    async def get_order_detail(self, order_sns: list[str], fields: str = ORDER_FIELDS) -> dict:
        """Maksimal 50 order_sn per panggilan."""
        return await self.call(
            "GET", "/api/v2/order/get_order_detail",
            {"order_sn_list": order_sns, "response_optional_fields": fields},
        )

    async def get_tracking_number(self, order_sn: str, package_number: str | None = None) -> dict:
        params = {"order_sn": order_sn}
        if package_number:
            params["package_number"] = package_number
        return await self.call("GET", "/api/v2/logistics/get_tracking_number", params)

    # Atur pengiriman dan cetak resi. Bentuk parameter dari dokumen resmi v2.logistics (lihat market/resi.py).
    @staticmethod
    def _pkg(order_sn: str, package_number: str | None, **extra) -> dict:
        # Shopee menolak package_number berupa teks kosong: kolomnya tidak dikirim kalau tidak ada.
        return {"order_sn": order_sn, **({"package_number": package_number} if package_number else {}), **extra}

    async def get_shipping_parameter(self, order_sn: str, package_number: str | None = None) -> dict:
        return await self.call("GET", "/api/v2/logistics/get_shipping_parameter", self._pkg(order_sn, package_number))

    async def ship_order(self, order_sn: str, package_number: str | None, method: str, detail: dict) -> dict:
        """method: pickup | dropoff. Tidak pernah diulang otomatis: satu panggilan berarti satu permintaan kirim."""
        return await self.call("POST", "/api/v2/logistics/ship_order",
                               body=self._pkg(order_sn, package_number, **{method: detail}))

    async def get_document_parameter(self, orders: list[dict]) -> list[dict]:
        r = await self.call("POST", "/api/v2/logistics/get_shipping_document_parameter", body={"order_list": orders})
        return r.get("result_list") or []

    async def create_document(self, orders: list[dict]) -> list[dict]:
        r = await self.call("POST", "/api/v2/logistics/create_shipping_document", body={"order_list": orders})
        return r.get("result_list") or []

    async def get_document_result(self, orders: list[dict]) -> list[dict]:
        r = await self.call("POST", "/api/v2/logistics/get_shipping_document_result", body={"order_list": orders})
        return r.get("result_list") or []

    async def download_document(self, orders: list[dict], doc_type: str) -> bytes:
        """Berkas resi. Kalau gagal, Shopee membalas JSON berisi error, bukan berkas."""
        path = "/api/v2/logistics/download_shipping_document"
        token = await self._access_token()
        ts = int(time.time())
        q = {"partner_id": self.partner_id, "timestamp": ts, "access_token": token, "shop_id": self.shop_id,
             "sign": sign(self._partner_key, self.partner_id, path, ts, token, self.shop_id)}
        r = await self.http.post(f"{self.base_url}{path}", params=q, timeout=30,
                                 json={"shipping_document_type": doc_type, "order_list": orders})
        if r.content[:1] == b"{" or r.status_code >= 400:
            data = _json(r, path)
            raise ShopeeError(path, data.get("error", "") or f"http {r.status_code}", data.get("message", ""))
        return r.content

    # Keuangan, iklan, retur
    async def get_escrow_batch(self, order_sns: list[str]) -> list[dict]:
        r = await self.call("POST", "/api/v2/payment/get_escrow_detail_batch", body={"order_sn_list": order_sns})
        rows = r if isinstance(r, list) else r.get("order_income_list") or []
        return [x.get("escrow_detail") or x for x in rows]

    async def get_ads_daily(self, day_from, day_to) -> list[dict]:
        r = await self.call("GET", "/api/v2/ads/get_all_cpc_ads_daily_performance",
                            {"start_date": day_from.strftime("%d-%m-%Y"), "end_date": day_to.strftime("%d-%m-%Y")})
        return r if isinstance(r, list) else r.get("daily_performance") or []

    async def get_return_list(self, time_from: int, time_to: int, page_no: int = 0) -> dict:
        """Rentang waktu maksimal 15 hari."""
        return await self.call("GET", "/api/v2/returns/get_return_list",
                               {"page_no": page_no, "page_size": 100,
                                "update_time_from": time_from, "update_time_to": time_to})

    async def update_stock(self, item_id: int, stocks: list[tuple[int, int]]) -> dict:
        """stocks: [(model_id, stok)], model_id 0 untuk produk tanpa varian. Maksimal 50 per panggilan."""
        body = {"item_id": item_id,
                "stock_list": [{"model_id": m, "seller_stock": [{"stock": int(q)}]} for m, q in stocks]}
        return await self.call("POST", "/api/v2/product/update_stock", body=body)

    async def update_price(self, item_id: int, prices: list[tuple[int, float]]) -> dict:
        """prices: [(model_id, harga asli)]. Maksimal 50 per panggilan."""
        body = {"item_id": item_id, "price_list": [{"model_id": m, "original_price": p} for m, p in prices]}
        return await self.call("POST", "/api/v2/product/update_price", body=body)

    async def upload_image(self, path: Path) -> str:
        """Unggah cover; kembalikan URL gambar (wajib untuk create_session)."""
        token = await self._access_token()
        api = "/api/v2/livestream/upload_image"
        ts = int(time.time())
        s = sign(self._partner_key, self.partner_id, api, ts, token, self.shop_id)
        q = {"partner_id": self.partner_id, "timestamp": ts, "access_token": token, "shop_id": self.shop_id, "sign": s}
        with path.open("rb") as f:
            r = await self.http.post(f"{self.base_url}{api}", params=q, files={"image": f})
        data = _json(r, api)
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


class ShopeeApp:
    """App Shopee (partner_id + partner_key) yang melayani banyak toko. Satu klien per toko lewat client(shop_id);
    semua klien berbagi satu koneksi HTTP."""

    def __init__(self, partner_id: int, partner_key: str, vault, base_url: str = "https://partner.shopeemobile.com",
                 live_shop_id: int = 0, timeout: float = 5.0, push_key: str = ""):
        if not partner_key:
            raise RuntimeError("SHOPEE_PARTNER_KEY belum di-set")
        self.partner_id, self._partner_key, self.vault = partner_id, partner_key, vault
        # Push ditandatangani dengan Push Partner Key sendiri. App lama tanpa kunci itu memakai partner_key.
        self._push_key = push_key or partner_key
        self.base_url = base_url.rstrip("/")
        self.live_shop_id = int(live_shop_id or 0)
        self.http = httpx.AsyncClient(timeout=timeout)

    @property
    def sandbox(self) -> bool:
        return "test-stable" in self.base_url

    def client(self, shop_id: int = 0) -> ShopeeClient:
        return ShopeeClient(self.partner_id, self._partner_key, int(shop_id or 0),
                            DbTokenStore(self.vault, int(shop_id or 0)), self.base_url, http=self.http)

    def live_client(self) -> ShopeeClient:
        """Klien toko live (aturan 4: satu avatar untuk satu toko)."""
        return self.client(self.live_shop_id)

    def auth_url(self, redirect: str) -> str:
        return self.client().auth_url(redirect)

    def verify_push(self, url: str, body: bytes, authorization: str | None) -> bool:
        return verify_push(self._push_key, url, body, authorization)

    async def connect(self, code: str, shop_id: int = 0, main_account_id: int = 0, by: str | None = None) -> list[int]:
        """Tukar code dari callback login dengan token, lalu simpan setiap toko. Mengembalikan daftar shop_id.

        Login akun toko mengirim shop_id. Login akun utama (main account) mengirim main_account_id, dan token/get
        mengembalikan semua toko di bawahnya (shop_id_list).
        """
        c = self.client()
        if shop_id:
            body = {"code": code, "shop_id": int(shop_id), "partner_id": self.partner_id}
        elif main_account_id:
            body = {"code": code, "main_account_id": int(main_account_id), "partner_id": self.partner_id}
        else:
            raise RuntimeError("Shopee tidak mengirim shop_id atau main_account_id")
        data = await c._public_post("/api/v2/auth/token/get", body)
        shops = [int(shop_id)] if shop_id else [int(x) for x in data.get("shop_id_list") or []]
        if not shops:
            raise RuntimeError("Akun ini tidak punya toko yang bisa dihubungkan")
        expire_at = time.time() + int(data["expire_in"])
        tokens = {"access_token": data["access_token"], "refresh_token": data["refresh_token"], "expire_at": expire_at}
        for sid in shops:
            self.vault.save_shop("shopee", sid, tokens, expire_at=expire_at, by=by)
        for sid in shops:
            try:
                info = await self.client(sid).get_shop_info()
                self.vault.save_shop("shopee", sid, self.vault.tokens("shopee", sid) or tokens, expire_at=expire_at,
                                     name=info.get("shop_name") or None, region=info.get("region") or None)
            except Exception as e:  # noqa: BLE001 - nama toko hanya pelengkap
                log.warning("Nama toko Shopee %s tidak bisa diambil: %s", sid, e)
        return shops

    async def aclose(self) -> None:
        await self.http.aclose()
