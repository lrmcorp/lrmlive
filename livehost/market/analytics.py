"""Hitungan halaman Performa, Laba, Iklan, dan Stok. Semua tanggal dalam WIB, berdasarkan tanggal pesanan dibuat.

Aturan angka: tidak ada perkiraan yang disamarkan. Pesanan yang rincian dananya belum ada tidak masuk hitungan laba,
barang tanpa HPP disebut jumlahnya, dan perbandingan hanya diberikan kalau periode pembandingnya lengkap.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from ..db import AdSpend, BizCost, Order, SkuCost, StockItem, as_utc

WIB = timezone(timedelta(hours=7))
MAX_DAYS = 366


def day_start(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=WIB)


def db_time(sm, dt: datetime) -> datetime:
    """SQLite menyimpan waktu UTC tanpa zona; Postgres menerima keduanya."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if sm.kw["bind"].dialect.name == "sqlite" else dt


def days_of(d1: date, d2: date) -> list[str]:
    return [(d1 + timedelta(days=i)).isoformat() for i in range((d2 - d1).days + 1)]


def item_sales(items: list[dict] | None, total: float) -> tuple[float, int]:
    """Nilai barang (harga x pcs) dan jumlah pcs. Harga kosong: total pesanan dibagi rata per pcs."""
    items = items or []
    pcs = sum(int(i.get("qty") or 0) for i in items)
    if not pcs:
        return float(total or 0), 0
    each = float(total or 0) / pcs
    return sum((float(i["price"]) if i.get("price") not in (None, "") else each) * int(i.get("qty") or 0)
               for i in items), pcs


def sku_key(i: dict) -> str:
    return ((i.get("sku") or "").strip() or f"tanpa-kode:{i.get('name', '')}")[:320]


def _orders(s, sm, d1: date, d2: date, platform: str | None, shop: str | None):
    q = select(Order).where(Order.create_time >= db_time(sm, day_start(d1)),
                            Order.create_time < db_time(sm, day_start(d2 + timedelta(days=1))))
    if platform == "shopee":
        q = q.where((Order.platform == "shopee") | Order.platform.is_(None))
    elif platform:
        q = q.where(Order.platform == platform)
    if shop:
        q = q.where(Order.shop_id == shop)
    return s.scalars(q.execution_options(yield_per=1000))


def _wib_day(o: Order) -> str:
    return as_utc(o.create_time).astimezone(WIB).date().isoformat()


def performance(sm, d1: date, d2: date, platform: str | None, shop: str | None, names: dict, complete_from: datetime | None) -> dict:
    n = (d2 - d1).days + 1
    p1, p2 = d1 - timedelta(days=n), d1 - timedelta(days=1)

    def blank():
        return {"omzet": 0.0, "pesanan": 0, "pcs": 0, "batal": 0}

    cur, prev = blank(), blank()
    daily = {d: {"day": d, **blank()} for d in days_of(p1, d2)}
    shops: dict[tuple, list] = defaultdict(lambda: [blank(), blank()])
    prods: dict[str, list] = {}
    with sm() as s:
        for o in _orders(s, sm, p1, d2, platform, shop):
            if o.status == "UNPAID":
                continue
            day = _wib_day(o)
            now = day >= d1.isoformat()
            key = (o.platform or "shopee", o.shop_id or "")
            buckets = [cur if now else prev, daily[day], shops[key][0 if now else 1]]
            if o.status == "CANCELLED":
                for b in buckets:
                    b["batal"] += 1
                continue
            sales, pcs = item_sales(o.items, o.total_amount)
            for b in buckets:
                b["omzet"] += sales
                b["pesanan"] += 1
                b["pcs"] += pcs
            for i in o.items or []:
                p = prods.setdefault(sku_key(i), [i.get("name") or sku_key(i), i.get("variant") or "", 0.0, 0.0])
                p[2 if now else 3] += item_sales([i], 0)[0]
    full = complete_from is not None and complete_from <= day_start(p1)

    def out(b):
        paid = b["pesanan"]
        return {**b, "omzet": round(b["omzet"], 2), "rata": round(b["omzet"] / paid, 2) if paid else 0,
                "batal_persen": round(100 * b["batal"] / (paid + b["batal"]), 1) if paid + b["batal"] else 0}

    moves = [{"sku": k, "name": v[0], "variant": v[1], "omzet": round(v[2], 2), "prev": round(v[3], 2),
              "diff": round(v[2] - v[3], 2)} for k, v in prods.items()]
    return {
        "from": d1.isoformat(), "to": d2.isoformat(), "prev_from": p1.isoformat(), "prev_to": p2.isoformat(),
        "comparable": full, "complete_from": complete_from.astimezone(WIB).date().isoformat() if complete_from else None,
        "complete": complete_from is not None and complete_from <= day_start(d1),
        "now": out(cur), "prev": out(prev) if full else None,
        "daily": [out(daily[d]) for d in days_of(d1, d2)],
        "shops": sorted(({"platform": k[0], "shop_id": k[1], "name": names.get(k) or k[1] or "Tanpa toko", **out(a),
                          "prev_omzet": round(b["omzet"], 2) if full else None} for k, (a, b) in shops.items()),
                        key=lambda x: -x["omzet"]),
        "top": sorted((m for m in moves if m["omzet"] > 0), key=lambda m: -m["omzet"])[:8],
        "up": sorted((m for m in moves if m["diff"] > 0), key=lambda m: -m["diff"])[:5] if full else [],
        "down": sorted((m for m in moves if m["diff"] < 0), key=lambda m: m["diff"])[:5] if full else [],
    }


def biz_costs_per_day(costs: list[BizCost], d1: date, d2: date) -> tuple[dict[str, float], dict[str, float]]:
    """(total per hari, total per nama). Biaya bulanan dibagi jumlah hari bulan itu."""
    per_day: dict[str, float] = defaultdict(float)
    per_name: dict[str, float] = defaultdict(float)
    for c in costs:
        for d in days_of(d1, d2):
            if c.kind == "sekali":
                hit = d == c.start_day
            else:
                hit = c.start_day <= d and (not c.end_day or d <= c.end_day)
            if not hit:
                continue
            v = c.amount
            if c.kind == "bulanan":
                v /= calendar.monthrange(int(d[:4]), int(d[5:7]))[1]
            per_day[d] += v
            per_name[c.name] += v
    return per_day, per_name


def profit(sm, d1: date, d2: date, platform: str | None, shop: str | None, vat: float) -> dict:
    """Laba bersih per hari: penjualan - potongan - penyesuaian - HPP - iklan - biaya usaha."""
    cols = ("orders", "sales", "fees", "refund", "hpp", "ads", "biz")
    daily = {d: {"day": d, **dict.fromkeys(cols, 0.0), "orders": 0} for d in days_of(d1, d2)}
    fee_names: dict[str, float] = defaultdict(float)
    waiting, waiting_sales, no_cost_pcs, topup = 0, 0.0, 0, 0.0
    no_cost: set[str] = set()
    with sm() as s:
        cost = {c.sku: c.cost for c in s.scalars(select(SkuCost))}
        for o in _orders(s, sm, d1, d2, platform, shop):
            if o.status in ("UNPAID", "CANCELLED"):
                continue
            sales, _ = item_sales(o.items, o.total_amount)
            if not o.income:
                waiting += 1
                waiting_sales += sales
                continue
            r = order_profit(o, sales, cost)
            b = daily[_wib_day(o)]
            b["orders"] += 1
            for k in ("sales", "fees", "refund", "hpp"):
                b[k] += r[k]
            for k, v in r["fee_names"].items():
                fee_names[k] += v
            topup += r["fee_names"].get("Isi saldo iklan dan biaya teknis", 0)
            no_cost |= r["no_cost"]
            no_cost_pcs += r["no_cost_pcs"]
        q = select(AdSpend).where(AdSpend.day >= d1.isoformat(), AdSpend.day <= d2.isoformat())
        if platform:
            q = q.where(AdSpend.platform == platform)
        if shop:
            q = q.where(AdSpend.shop_id == shop)
        for a in s.scalars(q):
            daily[a.day]["ads"] += a.expense * (1 + vat / 100)
        costs = list(s.scalars(select(BizCost)))
    # Biaya usaha milik semua toko: tidak bisa dibebankan ke satu toko, jadi hanya dihitung tanpa filter toko.
    whole = not platform and not shop
    per_day, per_name = biz_costs_per_day(costs, d1, d2) if whole else ({}, {})
    for d, v in per_day.items():
        daily[d]["biz"] = v
    rows = []
    for b in daily.values():
        b["net"] = b["sales"] - b["fees"] - b["refund"]
        b["profit"] = b["net"] - b["hpp"] - b["ads"] - b["biz"]
        b["roas"] = round(b["sales"] / b["ads"], 2) if b["ads"] else None
        rows.append({k: round(v, 2) if isinstance(v, float) else v for k, v in b.items()})
    tot = {k: round(sum(r[k] for r in rows), 2) for k in (*cols, "net", "profit")}
    tot["roas"] = round(tot["sales"] / tot["ads"], 2) if tot["ads"] else None
    tot["margin"] = round(100 * tot["profit"] / tot["sales"], 1) if tot["sales"] else None

    def parts(d):
        return [{"name": k, "amount": round(v, 2)} for k, v in sorted(d.items(), key=lambda x: -abs(x[1])) if round(v)]

    return {"from": d1.isoformat(), "to": d2.isoformat(), "totals": tot, "daily": rows, "fees": parts(fee_names),
            "costs": parts(per_name), "biz_included": whole, "vat": vat,
            "waiting": {"orders": waiting, "sales": round(waiting_sales, 2)},
            "no_cost": {"skus": len(no_cost), "pcs": no_cost_pcs}, "ads_topup": round(topup, 2)}


def order_profit(o: Order, sales: float, cost: dict[str, float]) -> dict:
    """Satu pesanan yang rincian dananya sudah ada. Potongan yang tidak bernama dihitung dari selisihnya, supaya
    penjualan - potongan - penyesuaian selalu sama dengan dana bersih dari platform."""
    inc = o.income
    fees = dict(inc.get("fees") or {})
    refund = float(inc.get("refund") or 0)
    rest = sales - sum(fees.values()) - refund - float(inc["net"])
    if abs(rest) >= 1:
        fees["Ongkir, subsidi, dan lainnya"] = rest
    hpp, missing, pcs = 0.0, set(), 0
    for i in o.items or []:
        k, q = sku_key(i), int(i.get("qty") or 0)
        if k in cost:
            hpp += cost[k] * q
        else:
            missing.add(k)
            pcs += q
    return {"sales": sales, "fees": sales - refund - float(inc["net"]), "fee_names": fees, "refund": refund,
            "net": float(inc["net"]), "hpp": hpp, "no_cost": missing, "no_cost_pcs": pcs}


def transactions(sm, d1: date, d2: date, platform, shop, names: dict, limit: int = 500) -> dict:
    rows, total = [], 0
    with sm() as s:
        cost = {c.sku: c.cost for c in s.scalars(select(SkuCost))}
        found = [o for o in _orders(s, sm, d1, d2, platform, shop) if o.status not in ("UNPAID", "CANCELLED")]
        total = len(found)
        for o in sorted(found, key=lambda o: as_utc(o.create_time), reverse=True)[:limit]:
            sales, pcs = item_sales(o.items, o.total_amount)
            k = (o.platform or "shopee", o.shop_id or "")
            row = {"order_id": o.order_id or o.order_sn, "platform": k[0], "shop_name": names.get(k) or k[1],
                   "create_time": as_utc(o.create_time).isoformat(), "pcs": pcs, "sales": round(sales, 2), "ready": bool(o.income)}
            if o.income:
                r = order_profit(o, sales, cost)
                row |= {"fees": round(r["fees"], 2), "refund": round(r["refund"], 2), "net": round(r["net"], 2), "hpp": round(r["hpp"], 2),
                        "gross": round(r["net"] - r["hpp"], 2), "no_cost": bool(r["no_cost"])}
            rows.append(row)
    return {"rows": rows, "total": total}


def sku_costs(sm, days: int = 90) -> list[dict]:
    """Semua kode barang yang terjual belakangan ini atau ada di stok, dengan HPP yang sudah diisi."""
    today = datetime.now(WIB).date()
    seen: dict[str, dict] = {}
    with sm() as s:
        for o in _orders(s, sm, today - timedelta(days=days - 1), today, None, None):
            if o.status in ("UNPAID", "CANCELLED"):
                continue
            for i in o.items or []:
                r = seen.setdefault(sku_key(i), {"name": i.get("name") or "", "variant": i.get("variant") or "", "pcs": 0, "price": i.get("price")})
                r["pcs"] += int(i.get("qty") or 0)
        for x in s.scalars(select(StockItem)):
            seen.setdefault(sku_key({"sku": x.sku, "name": x.name}), {"name": x.name, "variant": x.variant, "pcs": 0, "price": x.price})
        cost = {c.sku: c.cost for c in s.scalars(select(SkuCost))}
    for k in cost:
        seen.setdefault(k, {"name": "", "variant": "", "pcs": 0, "price": None})
    return sorted(({"sku": k, **v, "cost": cost.get(k)} for k, v in seen.items()), key=lambda r: (r["cost"] is not None, -r["pcs"]))


def ads(sm, d1: date, d2: date, shop: str | None, names: dict, vat: float) -> dict:
    keys = ("expense", "gmv", "clicks", "impressions", "orders")
    daily = {d: {"day": d, **dict.fromkeys(keys, 0)} for d in days_of(d1, d2)}
    shops: dict[tuple, dict] = {}
    with sm() as s:
        q = select(AdSpend).where(AdSpend.day >= d1.isoformat(), AdSpend.day <= d2.isoformat())
        if shop:
            q = q.where(AdSpend.shop_id == shop)
        for a in s.scalars(q):
            sh = shops.setdefault((a.platform, a.shop_id), dict.fromkeys(keys, 0))
            for k in keys:
                v = getattr(a, k) * ((1 + vat / 100) if k == "expense" else 1)
                daily[a.day][k] += v
                sh[k] += v

    def out(b):
        return {**b, "expense": round(b["expense"], 2), "gmv": round(b["gmv"], 2),
                "roas": round(b["gmv"] / b["expense"], 2) if b["expense"] else None}

    tot = out({k: sum(b[k] for b in daily.values()) for k in keys})
    return {"from": d1.isoformat(), "to": d2.isoformat(), "vat": vat, "totals": tot, "daily": [out(b) for b in daily.values()],
            "shops": sorted(({"platform": k[0], "shop_id": k[1], "name": names.get(k) or k[1], **out(v)} for k, v in shops.items()),
                            key=lambda x: -x["expense"])}


def stock(sm, platform: str | None, shop: str | None, names: dict) -> dict:
    """Stok per varian dan perkiraan habis dari penjualan 14 hari terakhir (batal tidak dihitung)."""
    today = datetime.now(WIB).date()
    sold: dict[tuple, int] = defaultdict(int)
    with sm() as s:
        for o in _orders(s, sm, today - timedelta(days=13), today, platform, shop):
            if o.status in ("UNPAID", "CANCELLED"):
                continue
            for i in o.items or []:
                sold[(o.shop_id, i.get("item_id"), i.get("model_id") or 0)] += int(i.get("qty") or 0)
        q = select(StockItem)
        if platform:
            q = q.where(StockItem.platform == platform)
        if shop:
            q = q.where(StockItem.shop_id == shop)
        rows, last = [], None
        for x in s.scalars(q):
            n = sold.get((x.shop_id, x.item_id, x.model_id), 0)
            last = max(filter(None, (last, as_utc(x.updated_at))))
            rows.append({"platform": x.platform, "shop_id": x.shop_id, "shop_name": names.get((x.platform, x.shop_id)) or x.shop_id,
                         "name": x.name, "variant": x.variant, "sku": x.sku, "stock": x.stock, "price": x.price, "sold": n,
                         "days_left": round(x.stock / (n / 14), 1) if n else None})
    rows.sort(key=lambda r: (r["stock"] > 0, r["days_left"] is None, r["days_left"] or 0, r["name"]))
    return {"rows": rows, "updated_at": last.isoformat() if last else None}
