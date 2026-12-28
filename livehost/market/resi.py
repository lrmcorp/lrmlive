"""Atur pengiriman dan cetak resi untuk banyak pesanan sekaligus, dari semua toko.

Urutannya sama dengan di Seller Center: pesanan "perlu dikirim" diatur pengirimannya (dijemput kurir atau diantar ke
counter), platform mengeluarkan nomor resi, lalu resinya dicetak. Bentuk panggilan mengikuti dokumen Shopee v2.logistics
dan TikTok Shop fulfillment 202309.

Aturan yang dijaga:
- Status pesanan selalu diambil ulang dari platform sebelum dikirim, supaya pesanan yang baru dibatalkan tidak ikut.
- Permintaan kirim tidak pernah diulang otomatis. Kalau platform tidak membalas, statusnya dicek dan admin diberi tahu.
- Kalau kurir tidak menerima cara kirim yang dipilih, pesanan itu ditolak dengan alasan, bukan diganti diam-diam.
- PDF resi memuat alamat pembeli: hanya disimpan di memori sebentar, tidak di disk atau database.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import secrets
import time
from collections import defaultdict
from urllib.parse import urlparse

import httpx

from ..db import Order, utcnow
from ..shopee.client import ShopeeError
from ..shopee.orders import upsert_orders
from ..textutil import err_text
from ..tiktok.client import TikTokError
from ..tiktok.orders import upsert_tiktok_orders
from .vault import CONNECTED

log = logging.getLogger(__name__)

METHODS = {"pickup": "Pickup kurir", "dropoff": "Antar ke counter"}
TO_ARRANGE = ("READY_TO_SHIP", "RETRY_SHIP")
ACTIVE = (*TO_ARRANGE, "PROCESSED")
MAX_ORDERS = 50  # batas Shopee per panggilan dokumen
PDF_TTL = 900
INSTANT = re.compile(r"instant|same ?-?day", re.I)
CARGO = re.compile(r"kargo|cargo|truck|jtr", re.I)


class ResiError(RuntimeError):
    """Pesan untuk admin, sudah dalam bahasa yang bisa ditindaklanjuti."""


def stage(o: Order) -> str | None:
    """kirim (perlu dikirim) | cetak (siap cetak) | selesai (sudah dicetak); None kalau sudah lewat dari gudang."""
    if o.status == "RETRY_SHIP" or (o.status == "READY_TO_SHIP" and not o.arranged_at):
        return "kirim"
    if o.status in ("READY_TO_SHIP", "PROCESSED"):
        return "selesai" if o.printed_at else "cetak"
    return None


def ship_type(carrier: str | None) -> str:
    c = carrier or ""
    return "instant" if INSTANT.search(c) else "kargo" if CARGO.search(c) else "reguler"


def _why(e: Exception) -> str:
    if isinstance(e, ResiError):
        return str(e)
    if isinstance(e, (ShopeeError, TikTokError)):
        name = "Shopee" if isinstance(e, ShopeeError) else "TikTok"
        return f"Ditolak {name}: {e.message or getattr(e, 'error', '') or 'tanpa keterangan'}"[:240]
    if isinstance(e, httpx.HTTPError):
        return "Platform tidak membalas. Tunggu sebentar, lalu muat ulang sebelum mencoba lagi."
    log.warning("Resi gagal: %s", err_text(e))
    return err_text(e)[:240]


def shipping_detail(param: dict, method: str) -> dict:
    """Isi kolom pickup atau dropoff untuk ship_order dari jawaban get_shipping_parameter."""
    need = param.get("info_needed") or {}
    if method not in need:
        other = [METHODS[m] for m in METHODS if m in need]
        raise ResiError(f"Kurir ini tidak menerima {METHODS[method].lower()}."
                        + (f" Pilih {other[0].lower()}." if other else " Atur di Seller Center."))
    fields = set(need[method] or [])
    if method == "pickup":
        if not fields:
            return {}
        addrs = (param.get("pickup") or {}).get("address_list") or []
        if not addrs:
            raise ResiError("Alamat pickup belum diatur di Seller Center.")
        flagged = [a for f in ("pickup_address", "default_address") for a in addrs if f in (a.get("address_flag") or [])]
        addr = (flagged or addrs)[0]
        out = {"address_id": addr["address_id"]}
        slots = addr.get("time_slot_list") or []
        if slots:
            best = next((x for x in slots if "recommended" in (x.get("flags") or [])), slots[0])
            if best.get("pickup_time_id"):
                out["pickup_time_id"] = best["pickup_time_id"]
        if fields - {"address_id", "pickup_time_id"}:
            raise ResiError("Kurir ini meminta nomor resi manual. Atur di Seller Center.")
        return out
    if not fields:
        return {}
    branches = (param.get("dropoff") or {}).get("branch_list") or []
    if fields == {"branch_id"} and len(branches) == 1:
        return {"branch_id": branches[0]["branch_id"]}
    raise ResiError("Kurir ini meminta cabang atau nama pengirim. Atur di Seller Center, atau pilih pickup kurir.")


def merge_pdfs(parts: list[bytes]) -> bytes:
    from pypdf import PdfWriter

    w = PdfWriter()
    for b in parts:
        w.append(io.BytesIO(b))
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


class ResiDesk:
    wait_sec, step_sec = 25.0, 1.5

    def __init__(self, sm, market):
        self.sm, self.market = sm, market
        self._busy: set[str] = set()
        self._pdfs: dict[str, tuple[float, int, bytes]] = {}

    # Pesanan
    def _rows(self, keys: list[str]) -> dict[str, Order]:
        with self.sm() as s:
            return {k: r for k in keys if (r := s.get(Order, k)) is not None}

    def _mark(self, key: str, **vals) -> None:
        with self.sm() as s:
            row = s.get(Order, key)
            if row is not None:
                for k, v in vals.items():
                    setattr(row, k, v)
                s.commit()

    async def _fresh(self, platform: str, shop_id: str, rows: list[Order]) -> dict[str, list[dict]]:
        """Ambil ulang pesanan dari platform, simpan, dan kembalikan paketnya: kunci pesanan -> [{number, carrier}]."""
        shop = self.market.vault.get(platform, shop_id)
        if shop is None or shop.status != CONNECTED:
            raise ResiError("Toko ini perlu dihubungkan ulang di Pengaturan.")
        ids = [r.order_id or r.order_sn for r in rows]
        out: dict[str, list[dict]] = {}
        if platform == "shopee":
            det = (await self.market.shopee.client(int(shop_id)).get_order_detail(ids)).get("order_list") or []
            upsert_orders(self.sm, det, shop_id)
            for o in det:
                out[o["order_sn"]] = [{"number": p.get("package_number") or None, "carrier": p.get("shipping_carrier")
                                       or o.get("shipping_carrier") or ""} for p in o.get("package_list") or [{}]]
        else:
            det = await self.market.tiktok.get_orders(shop_id, ids)
            upsert_tiktok_orders(self.sm, shop_id, det)
            for o in det:
                pk = {str(x) for x in ([p.get("id") for p in o.get("packages") or []]
                                       or [li.get("package_id") for li in o.get("line_items") or []]) if x}
                out[f"tiktok:{o['id']}"] = [{"number": x, "carrier": o.get("shipping_provider") or ""} for x in sorted(pk)]
        return out

    async def _by_shop(self, keys: list[str], work) -> list[dict]:
        """Kelompokkan per toko, jalankan `work` per toko bersamaan, kembalikan hasil sesuai urutan yang diminta."""
        keys = list(dict.fromkeys(keys))
        res: dict[str, dict] = {}
        rows = self._rows(keys)
        groups = defaultdict(list)
        mine = []
        for k in keys:
            if k not in rows:
                res[k] = {"key": k, "ok": False, "error": "Pesanan tidak ditemukan."}
            elif k in self._busy:
                res[k] = {"key": k, "ok": False, "error": "Pesanan ini sedang diproses."}
            else:
                self._busy.add(k)
                mine.append(k)
                groups[(rows[k].platform or "shopee", rows[k].shop_id or "")].append(rows[k])

        async def run(plat, shop, group):
            try:
                packs = await self._fresh(plat, shop, group)
                await work(plat, shop, [r.order_sn for r in group], packs, res)
            except Exception as e:  # noqa: BLE001 - satu toko gagal tidak boleh menggagalkan toko lain
                for r in group:
                    res.setdefault(r.order_sn, {"key": r.order_sn, "ok": False, "error": _why(e)})

        try:
            await asyncio.gather(*(run(p, sh, g) for (p, sh), g in groups.items()))
        finally:
            self._busy.difference_update(mine)
        after = self._rows(keys)
        for k in keys:
            res.setdefault(k, {"key": k, "ok": False, "error": "Tidak ada balasan dari platform."})
            res[k]["order_id"] = (after[k].order_id or k) if k in after else k
            res[k]["tracking_number"] = after[k].tracking_number if k in after else None
        return [res[k] for k in keys]

    # Atur pengiriman
    async def arrange(self, keys: list[str], method: str) -> list[dict]:
        sem = asyncio.Semaphore(4)

        async def work(plat, shop, sns, packs, res):
            async def one(k):
                async with sem:
                    try:
                        await self._arrange_one(plat, shop, k, packs.get(k), method)
                        res[k] = {"key": k, "ok": True}
                    except Exception as e:  # noqa: BLE001
                        res[k] = {"key": k, "ok": False, "error": _why(e)}

            await asyncio.gather(*(one(k) for k in sns))

        return await self._by_shop(keys, work)

    async def _arrange_one(self, plat: str, shop: str, key: str, packs: list[dict] | None, method: str) -> None:
        row = self._rows([key]).get(key)
        if packs is None or row is None:
            raise ResiError("Pesanan ini tidak ada lagi di platform.")
        if stage(row) != "kirim":
            raise ResiError("Pengiriman pesanan ini sudah diatur." if stage(row) else
                            "Pesanan ini sudah tidak perlu dikirim (batal atau sudah jalan).")
        sent = False
        try:
            for p in packs:
                if plat == "shopee":
                    c = self.market.shopee.client(int(shop))
                    detail = shipping_detail(await c.get_shipping_parameter(key, p["number"]), method)
                    await c.ship_order(key, p["number"], method, detail)
                else:
                    await self.market.tiktok.ship_package(shop, p["number"],
                                                          "PICKUP" if method == "pickup" else "DROP_OFF")
                sent = True
            if not packs:
                raise ResiError("TikTok belum membuat paket untuk pesanan ini. Coba lagi beberapa menit lagi.")
        except httpx.HTTPError:
            # Tidak ada balasan: permintaan mungkin sudah diterima. Statusnya yang menentukan, bukan tebakan.
            await self._refresh(plat, shop, key)
            now = self._rows([key])[key]
            if now.status != "PROCESSED":
                raise ResiError("Platform tidak membalas, jadi belum pasti terkirim. Muat ulang satu menit lagi sebelum "
                                "mencoba lagi.") from None
        except (ShopeeError, TikTokError) as e:
            if sent:
                raise ResiError("Sebagian paket pesanan ini sudah diatur, sisanya ditolak: "
                                f"{e.message}. Selesaikan di Seller Center.") from None
            raise
        self._mark(key, arranged_at=utcnow(), printed_at=None, printed_by=None)
        await self._refresh(plat, shop, key)

    async def _refresh(self, plat: str, shop: str, key: str) -> None:
        """Ambil status dan resi terbaru. Gagal di sini tidak membatalkan pengiriman yang sudah diatur."""
        try:
            job = self.market.job(plat, shop)
            row = self._rows([key])[key]
            await job.refresh_orders([row.order_id or key])
            if plat == "shopee":
                await job.fetch_tracking(key, self._rows([key])[key].package_number)
        except Exception as e:  # noqa: BLE001
            log.info("status %s belum bisa diperbarui: %s", key, err_text(e))

    # Cetak resi
    async def labels(self, keys: list[str], user_id: int, by: str) -> dict:
        parts: dict[str, list[tuple[str, bytes]]] = defaultdict(list)
        deadline = time.monotonic() + self.wait_sec

        async def work(plat, shop, sns, packs, res):
            jobs = []
            for k in sns:
                row = self._rows([k])[k]
                if stage(row) == "kirim":
                    res[k] = {"key": k, "ok": False, "error": "Atur pengirimannya dulu, resinya belum ada."}
                elif stage(row) is None:
                    res[k] = {"key": k, "ok": False, "error": "Pesanan ini batal atau sudah dibawa kurir."}
                elif not packs.get(k):
                    res[k] = {"key": k, "ok": False, "error": "Paketnya belum dibuat platform. Coba lagi sebentar lagi."}
                else:
                    jobs += [{"key": k, **p} for p in packs[k]]
            fn = self._shopee_docs if plat == "shopee" else self._tiktok_docs
            pdfs, errors = await fn(shop, jobs, deadline)
            for j in jobs:
                k = j["key"]
                if k in errors:
                    res[k] = {"key": k, "ok": False, "error": errors[k]}
                else:
                    res.setdefault(k, {"key": k, "ok": True})
            parts[f"{plat}:{shop}"] = pdfs

        results = await self._by_shop(keys, work)
        blobs = [b for k in parts for _, b in sorted(parts[k], key=lambda x: x[0])]
        token = None
        if blobs:
            try:
                pdf = await asyncio.to_thread(merge_pdfs, blobs) if len(blobs) > 1 else blobs[0]
            except Exception as e:  # noqa: BLE001 - pypdf melempar banyak jenis error untuk PDF rusak
                log.warning("PDF resi tidak bisa digabung: %s", err_text(e))
                return {"results": [{**r, "ok": False, "error": "PDF resi dari platform rusak. Coba lagi."} if r["ok"]
                                    else r for r in results], "token": None}
            for r in results:
                if r["ok"]:
                    self._mark(r["key"], printed_at=utcnow(), printed_by=by)
            token = self._keep(pdf, user_id)
        return {"results": results, "token": token}

    async def _shopee_docs(self, shop: str, jobs: list[dict], deadline: float):
        c = self.market.shopee.client(int(shop))
        errors: dict[str, str] = {}
        pdfs: list[tuple[str, bytes]] = []

        async def tracking(j):
            while True:
                try:
                    tn = (await c.get_tracking_number(j["key"], j["number"]) or {}).get("tracking_number")
                except (ShopeeError, httpx.HTTPError) as e:
                    errors[j["key"]] = _why(e)
                    return
                if tn:
                    j["tn"] = tn
                    self._mark(j["key"], tracking_number=tn)
                    return
                if time.monotonic() > deadline:
                    errors[j["key"]] = "Shopee belum mengeluarkan nomor resi. Coba cetak lagi beberapa menit lagi."
                    return
                await asyncio.sleep(self.step_sec)

        sem = asyncio.Semaphore(4)

        async def limited(j):
            async with sem:
                await tracking(j)

        await asyncio.gather(*(limited(j) for j in jobs))
        jobs = [j for j in jobs if "tn" in j and j["key"] not in errors]
        for i in range(0, len(jobs), MAX_ORDERS):
            await self._shopee_batch(c, jobs[i:i + MAX_ORDERS], deadline, errors, pdfs)
        return pdfs, errors

    async def _shopee_batch(self, c, jobs, deadline, errors, pdfs) -> None:
        def ident(x):
            return x.get("order_sn") or x.get("key"), x.get("package_number") or x.get("number") or ""

        # Hasil per pesanan bisa tidak menyebut package_number: cocokkan persis dulu, lalu dengan nomor pesanan saja.
        def find(rows, j):
            return next((r for r in rows if ident(r) == ident(j)), None) or \
                next((r for r in rows if r.get("order_sn") == j["key"] and not r.get("package_number")), None) or {}

        def fail(j, r):
            errors[j["key"]] = "Shopee menolak membuat resi: " + (r.get("fail_message") or r.get("fail_error"))[:200]

        try:
            rows = await c.get_document_parameter([c._pkg(j["key"], j["number"]) for j in jobs])
            for j in jobs:
                r = find(rows, j)
                can = r.get("selectable_shipping_document_type") or []
                j["type"] = "THERMAL_AIR_WAYBILL" if "THERMAL_AIR_WAYBILL" in can else \
                    r.get("suggest_shipping_document_type") or "NORMAL_AIR_WAYBILL"
            rows = await c.create_document([c._pkg(j["key"], j["number"], tracking_number=j["tn"],
                                                   shipping_document_type=j["type"]) for j in jobs])
            for j in jobs:
                if find(rows, j).get("fail_error"):
                    fail(j, find(rows, j))
            wait, ready = [j for j in jobs if j["key"] not in errors], []
            while wait:
                rows = await c.get_document_result([c._pkg(j["key"], j["number"], shipping_document_type=j["type"])
                                                    for j in wait])
                left = []
                for j in wait:
                    r = find(rows, j)
                    if r.get("status") == "READY":
                        ready.append(j)
                    elif r.get("status") == "FAILED" or r.get("fail_error"):
                        fail(j, {"fail_error": "gagal dibuat", **{k: v for k, v in r.items() if v}})
                    else:
                        left.append(j)
                wait = left
                if wait and time.monotonic() > deadline:
                    for j in wait:
                        errors[j["key"]] = "Resi masih dibuat Shopee. Coba cetak lagi sebentar lagi."
                    break
                if wait:
                    await asyncio.sleep(self.step_sec)
        except (ShopeeError, httpx.HTTPError) as e:
            for j in jobs:
                errors.setdefault(j["key"], _why(e))
            return
        # Satu berkas hanya boleh berisi satu kurir dan satu jenis dokumen.
        groups = defaultdict(list)
        for j in ready:
            groups[(j["carrier"], j["type"])].append(j)
        for (carrier, kind), group in groups.items():
            try:
                blob = await c.download_document([c._pkg(j["key"], j["number"]) for j in group], kind)
                if blob[:5] != b"%PDF-":
                    raise ResiError("Kurir ini tidak memberi resi PDF. Cetak dari Seller Center.")
                pdfs.append((carrier, blob))
            except Exception as e:  # noqa: BLE001
                for j in group:
                    errors[j["key"]] = _why(e)

    async def _tiktok_docs(self, shop: str, jobs: list[dict], deadline: float):
        app = self.market.tiktok
        errors: dict[str, str] = {}
        pdfs: list[tuple[str, bytes]] = []
        sem = asyncio.Semaphore(4)

        async def one(j):
            async with sem:
                try:
                    d = await app.shipping_label(shop, j["number"])
                    url = d.get("doc_url") or ""
                    if urlparse(url).scheme != "https":
                        raise ResiError("TikTok belum membuat resi. Coba cetak lagi sebentar lagi.")
                    r = await app.http.get(url, timeout=30, follow_redirects=True)
                    if r.status_code != 200 or r.content[:5] != b"%PDF-":
                        raise ResiError("Berkas resi TikTok tidak bisa diunduh. Coba lagi.")
                    if d.get("tracking_number"):
                        self._mark(j["key"], tracking_number=d["tracking_number"])
                    pdfs.append((j["carrier"], r.content))
                except Exception as e:  # noqa: BLE001
                    errors[j["key"]] = _why(e)

        await asyncio.gather(*(one(j) for j in jobs))
        return pdfs, errors

    # Berkas sementara
    def _keep(self, pdf: bytes, user_id: int) -> str:
        now = time.monotonic()
        self._pdfs = {k: v for k, v in self._pdfs.items() if v[0] > now}
        while len(self._pdfs) >= 20:
            self._pdfs.pop(next(iter(self._pdfs)))
        token = secrets.token_urlsafe(24)
        self._pdfs[token] = (now + PDF_TTL, user_id, pdf)
        return token

    def pdf(self, token: str, user_id: int) -> bytes | None:
        """Hanya untuk akun yang mencetaknya, 15 menit."""
        exp, uid, blob = self._pdfs.get(token) or (0, None, None)
        return blob if exp > time.monotonic() and uid == user_id else None
