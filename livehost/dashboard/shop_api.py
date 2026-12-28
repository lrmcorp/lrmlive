"""Rute halaman toko: Pesanan & resi, Performa, Laba, Iklan, Retur, dan Stok.

Hak akses: Super Admin 1 hanya rute resi (daftar PACKING_OK di app.py). Laba dan Iklan hanya pemilik.
"""

from __future__ import annotations

import math
from datetime import date, datetime

from fastapi import Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..db import AdminUser, AppSetting, BizCost, MarketShop, Order, ReturnRec, SkuCost, as_utc
from ..market import analytics
from ..market.extras import WIB
from ..market.resi import ACTIVE, MAX_ORDERS, METHODS, ship_type, stage

VAT_KEY, VAT_DEFAULT = "ppn_iklan", 11.0
MAX_ROWS = 2000
PLATFORMS = ("shopee", "tiktok")


class ArrangeIn(BaseModel):
    orders: list[str] = Field(min_length=1, max_length=MAX_ORDERS)
    method: str


class OrdersIn(BaseModel):
    orders: list[str] = Field(min_length=1, max_length=MAX_ORDERS)


class CostIn(BaseModel):
    sku: str = Field(min_length=1, max_length=320)
    cost: float | None = None  # kosong = hapus


class BizIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    amount: float
    kind: str
    start_day: date
    end_day: date | None = None


class VatIn(BaseModel):
    percent: float


class BackfillIn(BaseModel):
    days: int


def add_shop_routes(app, ctx, auth, owner, audit, spawn) -> None:
    def need_market():
        if ctx.orders is None:
            raise HTTPException(409, "Belum ada toko yang bisa dihubungkan. Isi kunci Shopee atau TikTok di server dulu.")
        return ctx.orders

    def names(s) -> dict:
        return {(m.platform, m.shop_id): m.name for m in s.scalars(select(MarketShop))}

    def all_names() -> dict:
        with ctx.sm() as s:
            return names(s)

    def span(d1: date | None, d2: date | None) -> tuple[date, date]:
        today = datetime.now(WIB).date()
        d2 = d2 or today
        d1 = d1 or d2
        if d1 > d2:
            raise HTTPException(400, "Tanggal awal harus sebelum tanggal akhir")
        if (d2 - d1).days >= analytics.MAX_DAYS:
            raise HTTPException(400, "Rentang tanggal maksimal 366 hari")
        if d1.year < 2015 or d2.year > today.year + 1:
            raise HTTPException(400, "Tanggal di luar jangkauan")
        return d1, d2

    def pick(platform: str | None, shop: str | None) -> tuple[str | None, str | None]:
        if platform and platform not in PLATFORMS:
            raise HTTPException(400, "Platform tidak dikenal")
        return platform or None, shop or None

    def vat() -> float:
        with ctx.sm() as s:
            row = s.get(AppSetting, VAT_KEY)
            return float(row.value) if row else VAT_DEFAULT

    def extras_errors(kind: str) -> list[str]:
        return ctx.orders.extras.errors_for(kind) if ctx.orders is not None else []

    # Pesanan & resi
    @app.get("/api/resi", dependencies=[Depends(auth)])
    def resi():
        with ctx.sm() as s:
            nm = names(s)
            q = select(Order).where(Order.status.in_(ACTIVE)).order_by(Order.ship_by_date.is_(None), Order.ship_by_date,
                                                                      Order.create_time).limit(MAX_ROWS + 1)
            found = list(s.scalars(q))
        rows = []
        for o in found[:MAX_ROWS]:
            plat = o.platform or "shopee"
            rows.append({
                "key": o.order_sn, "order_id": o.order_id or o.order_sn, "platform": plat, "shop_id": o.shop_id or "",
                "shop_name": nm.get((plat, o.shop_id or "")) or o.shop_id or "", "stage": stage(o), "retry": o.status == "RETRY_SHIP",
                "create_time": as_utc(o.create_time).isoformat(),
                "ship_by": as_utc(o.ship_by_date).isoformat() if o.ship_by_date else None,
                "items": o.items or [], "buyer": o.buyer_username or "", "total": o.total_amount, "cod": bool(o.cod),
                "carrier": o.shipping_carrier or "", "type": ship_type(o.shipping_carrier), "tracking_number": o.tracking_number,
                "printed_at": as_utc(o.printed_at).isoformat() if o.printed_at else None, "printed_by": o.printed_by})
        return {"rows": rows, "capped": len(found) > MAX_ROWS, "methods": METHODS, "max": MAX_ORDERS}

    @app.post("/api/resi/arrange")
    async def resi_arrange(body: ArrangeIn, me: AdminUser = Depends(auth)):
        if body.method not in METHODS:
            raise HTTPException(400, "Pilih pickup kurir atau antar ke counter")
        res = await need_market().desk.arrange(body.orders, body.method)
        done = [r for r in res if r["ok"]]
        if done:
            audit(me, "atur pengiriman", f"{METHODS[body.method]}, {len(done)} pesanan: " + ", ".join(r["order_id"] for r in done)[:300])
        return {"results": res}

    @app.post("/api/resi/labels")
    async def resi_labels(body: OrdersIn, me: AdminUser = Depends(auth)):
        r = await need_market().desk.labels(body.orders, me.id, me.username)
        done = [x for x in r["results"] if x["ok"]]
        if done:
            audit(me, "cetak resi", f"{len(done)} pesanan: " + ", ".join(x["order_id"] for x in done)[:300])
        return {"results": r["results"], "pdf": f"/api/resi/pdf?id={r['token']}" if r["token"] else None}

    @app.get("/api/resi/pdf")
    def resi_pdf(id: str = Query(max_length=64), me: AdminUser = Depends(auth)):
        blob = need_market().desk.pdf(id, me.id)
        if blob is None:
            raise HTTPException(404, "Berkas resi sudah kedaluwarsa. Cetak ulang dari daftar pesanan.")
        return Response(blob, media_type="application/pdf",
                        headers={"Content-Disposition": 'inline; filename="resi.pdf"', "Cache-Control": "no-store"})

    @app.post("/api/resi/unprint")
    def resi_unprint(body: OrdersIn, me: AdminUser = Depends(auth)):
        n = 0
        with ctx.sm() as s:
            for k in dict.fromkeys(body.orders):
                o = s.get(Order, k)
                if o is not None and o.printed_at and stage(o) == "selesai":
                    o.printed_at = o.printed_by = None
                    n += 1
            s.commit()
        if n:
            audit(me, "tandai resi belum dicetak", f"{n} pesanan")
        return {"ok": True, "changed": n}

    # Performa
    @app.get("/api/performa", dependencies=[Depends(auth)])
    def performa(date_from: date | None = None, date_to: date | None = None, platform: str | None = None, shop: str | None = None):
        d1, d2 = span(date_from, date_to)
        platform, shop = pick(platform, shop)
        ex = ctx.orders.extras if ctx.orders is not None else None
        r = analytics.performance(ctx.sm, d1, d2, platform, shop, all_names(), ex.coverage(platform, shop) if ex else None)
        return {**r, "backfill": ex.backfill if ex else None, "can_backfill": bool(ex and ex.shops())}

    @app.post("/api/orders/backfill")
    async def backfill(body: BackfillIn, me: AdminUser = Depends(auth)):
        ex = need_market().extras
        if body.days not in (30, 60, 90, 180):
            raise HTTPException(400, "Pilih 30, 60, 90, atau 180 hari")
        if not ex.shops():
            raise HTTPException(409, "Belum ada toko yang terhubung")
        if ex.backfill and ex.backfill["running"]:
            raise HTTPException(409, "Riwayat sedang diambil")
        ex.backfill = {"running": True, "done": 0, "total": 0, "error": None, "since": None}
        spawn(ex.run_backfill(body.days))
        audit(me, "ambil riwayat pesanan", f"{body.days} hari")
        return ex.backfill

    # Data tambahan: ambil ulang sekarang
    @app.post("/api/data/{kind}/refresh")
    async def data_refresh(kind: str, me: AdminUser = Depends(auth)):
        if kind not in ("dana", "iklan", "retur", "stok"):
            raise HTTPException(404, "Data tidak dikenal")
        if kind in ("dana", "iklan"):
            owner(me)
        return await need_market().extras.refresh_all(kind)

    # Laba
    @app.get("/api/laba", dependencies=[Depends(owner)])
    def laba(date_from: date | None = None, date_to: date | None = None, platform: str | None = None, shop: str | None = None):
        d1, d2 = span(date_from, date_to)
        platform, shop = pick(platform, shop)
        ex = ctx.orders.extras if ctx.orders is not None else None
        cov = ex.coverage(platform, shop) if ex else None
        return {**analytics.profit(ctx.sm, d1, d2, platform, shop, vat()),
                "complete_from": cov.astimezone(WIB).date().isoformat() if cov else None,
                "complete": cov is not None and cov <= analytics.day_start(d1),
                "errors": extras_errors("dana") + extras_errors("iklan")}

    @app.get("/api/laba/transaksi", dependencies=[Depends(owner)])
    def laba_rows(date_from: date | None = None, date_to: date | None = None, platform: str | None = None, shop: str | None = None):
        d1, d2 = span(date_from, date_to)
        return analytics.transactions(ctx.sm, d1, d2, *pick(platform, shop), all_names())

    @app.get("/api/laba/hpp", dependencies=[Depends(owner)])
    def hpp():
        return analytics.sku_costs(ctx.sm)

    @app.put("/api/laba/hpp")
    def set_hpp(body: CostIn, me: AdminUser = Depends(owner)):
        if body.cost is not None and not (math.isfinite(body.cost) and 0 <= body.cost <= 1e9):
            raise HTTPException(400, "HPP harus angka 0 sampai 1 miliar")
        with ctx.sm() as s:
            row = s.get(SkuCost, body.sku)
            if body.cost is None:
                if row is not None:
                    s.delete(row)
            else:
                row = row or SkuCost(sku=body.sku, cost=0)
                row.cost, row.updated_by = body.cost, me.username
                s.add(row)
            s.commit()
        audit(me, "HPP produk", f"{body.sku}: " + ("dihapus" if body.cost is None else f"Rp{body.cost:,.0f}".replace(",", ".")))
        return {"ok": True}

    def biz_out(c: BizCost) -> dict:
        return {"id": c.id, "name": c.name, "amount": c.amount, "kind": c.kind, "start_day": c.start_day, "end_day": c.end_day}

    @app.get("/api/laba/biaya", dependencies=[Depends(owner)])
    def biaya():
        with ctx.sm() as s:
            rows = [biz_out(c) for c in s.scalars(select(BizCost).order_by(BizCost.start_day.desc(), BizCost.id.desc()))]
        return {"rows": rows, "vat": vat()}

    @app.post("/api/laba/biaya")
    def add_biaya(body: BizIn, me: AdminUser = Depends(owner)):
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "Isi nama biaya")
        if body.kind not in ("sekali", "harian", "bulanan"):
            raise HTTPException(400, "Pilih sekali, harian, atau bulanan")
        if not (math.isfinite(body.amount) and 0 < body.amount <= 1e12):
            raise HTTPException(400, "Jumlah biaya harus lebih dari 0")
        if body.end_day and body.end_day < body.start_day:
            raise HTTPException(400, "Tanggal selesai harus setelah tanggal mulai")
        with ctx.sm() as s:
            c = BizCost(name=name, amount=body.amount, kind=body.kind, start_day=body.start_day.isoformat(),
                        end_day=body.end_day.isoformat() if body.end_day and body.kind != "sekali" else None, created_by=me.username)
            s.add(c)
            s.commit()
            out = biz_out(c)
        audit(me, "tambah biaya usaha", f"{name}: Rp{body.amount:,.0f} {body.kind}".replace(",", "."))
        return out

    @app.delete("/api/laba/biaya/{row_id}")
    def del_biaya(row_id: int, me: AdminUser = Depends(owner)):
        with ctx.sm() as s:
            c = s.get(BizCost, row_id)
            if c is None:
                raise HTTPException(404, "Biaya tidak ditemukan")
            name = c.name
            s.delete(c)
            s.commit()
        audit(me, "hapus biaya usaha", name)
        return {"ok": True}

    @app.put("/api/laba/ppn")
    def set_vat(body: VatIn, me: AdminUser = Depends(owner)):
        if not (math.isfinite(body.percent) and 0 <= body.percent <= 100):
            raise HTTPException(400, "PPN harus 0 sampai 100 persen")
        with ctx.sm() as s:
            row = s.get(AppSetting, VAT_KEY) or AppSetting(key=VAT_KEY, value="")
            row.value = str(body.percent)
            s.add(row)
            s.commit()
        audit(me, "PPN iklan", f"{body.percent:g}%")
        return {"ok": True}

    # Iklan, retur, stok
    @app.get("/api/iklan", dependencies=[Depends(owner)])
    def iklan(date_from: date | None = None, date_to: date | None = None, platform: str | None = None, shop: str | None = None):
        d1, d2 = span(date_from, date_to)
        return {**analytics.ads(ctx.sm, d1, d2, pick(platform, shop)[1], all_names(), vat()), "errors": extras_errors("iklan")}

    @app.get("/api/retur", dependencies=[Depends(auth)])
    def retur(platform: str | None = None, shop: str | None = None):
        platform, shop = pick(platform, shop)
        with ctx.sm() as s:
            nm = names(s)
            q = select(ReturnRec).order_by(ReturnRec.create_time.desc()).limit(500)
            c = select(Order).where(Order.status == "IN_CANCEL").order_by(Order.update_time.desc()).limit(200)
            if shop:
                q, c = q.where(ReturnRec.shop_id == shop), c.where(Order.shop_id == shop)

            def shop_name(p, sid):
                return nm.get((p or "shopee", sid or "")) or sid or ""

            rows = [{"return_sn": r.return_sn, "order_id": r.order_id, "platform": r.platform, "shop_id": r.shop_id,
                     "shop_name": shop_name(r.platform, r.shop_id), "status": r.status, "reason": r.reason, "refund": r.refund_amount,
                     "items": r.items or [], "tracking_number": r.tracking_number,
                     "create_time": as_utc(r.create_time).isoformat() if r.create_time else None,
                     "due": as_utc(r.due_date).isoformat() if r.due_date else None} for r in s.scalars(q)]
            cancels = [{"order_id": o.order_id or o.order_sn, "platform": o.platform or "shopee", "shop_id": o.shop_id,
                        "shop_name": shop_name(o.platform, o.shop_id), "items": o.items or [], "total": o.total_amount,
                        "create_time": as_utc(o.create_time).isoformat()} for o in s.scalars(c)]
        return {"rows": rows, "cancels": cancels, "errors": extras_errors("retur")}

    @app.get("/api/stok", dependencies=[Depends(auth)])
    def stok(platform: str | None = None, shop: str | None = None):
        return {**analytics.stock(ctx.sm, *pick(platform, shop), all_names()), "errors": extras_errors("stok")}
