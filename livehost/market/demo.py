"""Shopee dan TikTok Shop tiruan untuk demo lokal dan test: tanpa akun, tanpa jaringan, semua data CONTOH.

Kode aplikasi yang dipakai tetap yang asli (klien, tanda tangan, sinkron, resi, laba); yang ditiru hanya jawaban server
platform, dengan bentuk dari dokumen resminya.
"""

from __future__ import annotations

import io
import json
import random
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
from cryptography.fernet import Fernet

from .extras import WIB

PRODUCTS = [(101, "Kuku Tempel French Almond", [("Nude Pink", "KT-ALM-NP"), ("Milky White", "KT-ALM-MW")], 32000, 11000),
            (102, "Kuku Tempel Glossy Coffin", [("Cherry", "KT-COF-CH"), ("Mocha", "KT-COF-MC")], 35000, 12500),
            (103, "Bulu Mata Natural 5 Pasang", [("Wispy", "BM-WSP"), ("Doll Eye", "BM-DOL")], 27500, 8500),
            (104, "Lem Bulu Mata Bening 5 ml", [], 18000, 5500),
            (105, "Cincin Titanium Minimalis", [("Ukuran 6", "CN-TI-6"), ("Ukuran 7", "CN-TI-7")], 24000, 7000),
            (106, "Anting Mutiara Korea", [], 21000, 6200)]
CARRIERS = ["SPX Standard", "SPX Hemat", "J&T Express", "JNE Reguler", "GrabExpress Instant", "SPX Instant", "J&T Cargo"]
BUYERS = ["rina_21", "sarikitty", "dewi.ayu", "tikaa88", "megaputri", "lia.shop", "putrinails", "niaaa_", "indah.w", "fitri.beauty"]


def label_pdf(text: str) -> bytes:
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (420, 595), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((14, 14, 405, 580), outline="black", width=2)
    d.multiline_text((30, 34), text, fill="black", spacing=10)
    buf = io.BytesIO()
    im.save(buf, "PDF")
    return buf.getvalue()


class FakeMarket:
    """Server Shopee (shop 9001, 9002) dan TikTok (shop tt1) tiruan. Pesanan berubah status saat dikirim lewat API."""

    SHOPEE = {9001: "Toko Contoh Kuku", 9002: "Toko Contoh Aksesori"}
    TIKTOK = {"tt1": "Contoh TikTok"}

    def __init__(self, days: int = 75, per_day: int = 7, seed: int = 7):
        self.calls: list[tuple[str, dict, dict]] = []
        self.orders: dict[int, dict[str, dict]] = {s: {} for s in self.SHOPEE}
        self.tt: dict[str, dict] = {}
        self.tracking: dict[str, str] = {}
        self.docs: dict[str, int] = {}  # order_sn -> berapa kali hasilnya ditanya
        rng = random.Random(seed)
        now = datetime.now(WIB)
        n = 0
        for back in range(days - 1, -1, -1):
            day = now - timedelta(days=back)
            for sid in self.SHOPEE:
                for _ in range(max(1, int(rng.gauss(per_day * (1.25 if sid == 9001 else .6) * (1 + .35 * (days - back) / days), 1.6)))):
                    n += 1
                    at = day.replace(hour=rng.randint(0, 23), minute=rng.randint(0, 59))
                    if at > now:
                        at = now - timedelta(minutes=rng.randint(5, 240))
                    self._shopee_order(sid, n, at, back, rng)
            for _ in range(rng.randint(1, 3)):
                n += 1
                self._tiktok_order(n, min(day, now - timedelta(minutes=rng.randint(30, 300))), back, rng)

    def _lines(self, rng):
        out = []
        for iid, name, variants, price, _ in rng.sample(PRODUCTS, rng.choice([1, 1, 1, 2])):
            v = rng.choice(range(len(variants))) if variants else None
            out.append({"item_id": iid, "model_id": iid * 10 + v + 1 if v is not None else 0, "item_name": name,
                        "model_name": variants[v][0] if v is not None else "", "item_sku": f"P{iid}",
                        "model_sku": variants[v][1] if v is not None else "", "model_quantity_purchased": rng.choice([1, 1, 2, 3]),
                        "model_discounted_price": float(price)})
        return out

    def _shopee_order(self, sid, n, at, back, rng):
        sn = f"{at:%y%m%d}CTH{n:05d}"
        items = self._lines(rng)
        r = rng.random()
        status = "CANCELLED" if r < .05 else "COMPLETED" if back > 6 else "SHIPPED" if back > 2 else \
            rng.choice(["READY_TO_SHIP", "READY_TO_SHIP", "PROCESSED", "SHIPPED"] if back else ["READY_TO_SHIP", "READY_TO_SHIP", "PROCESSED"])
        if back == 1 and r > .95:
            status = "IN_CANCEL"
        carrier = rng.choice(CARRIERS)
        ts = int(at.timestamp())
        self.orders[sid][sn] = {
            "order_sn": sn, "order_status": status, "create_time": ts, "update_time": ts + 60, "pay_time": ts + 30,
            "ship_by_date": ts + (6 * 3600 if "nstant" in carrier else 2 * 86400), "currency": "IDR", "cod": rng.random() < .2,
            "total_amount": sum(i["model_discounted_price"] * i["model_quantity_purchased"] for i in items) + 9000,
            "buyer_username": rng.choice(BUYERS), "shipping_carrier": carrier, "item_list": items,
            "package_list": [{"package_number": f"PK{n:07d}", "shipping_carrier": carrier}]}
        if status in ("PROCESSED", "SHIPPED", "COMPLETED"):
            self.tracking[sn] = f"CTHID{n:010d}"

    def _tiktok_order(self, n, at, back, rng):
        oid = f"5790000{n:08d}"
        status = "COMPLETED" if back > 7 else "IN_TRANSIT" if back > 2 else rng.choice(["AWAITING_SHIPMENT", "AWAITING_COLLECTION"])
        ts, items = int(at.timestamp()), self._lines(rng)
        self.tt[oid] = {
            "id": oid, "status": status, "create_time": ts, "update_time": ts + 60, "paid_time": ts + 30, "rts_sla_time": ts + 2 * 86400,
            "payment": {"total_amount": str(sum(i["model_discounted_price"] * i["model_quantity_purchased"] for i in items)), "currency": "IDR"},
            "recipient_address": {"name": rng.choice(BUYERS)}, "shipping_provider": "J&T Express", "packages": [{"id": f"TP{n}"}],
            "tracking_number": f"TTJT{n:08d}" if status != "AWAITING_SHIPMENT" else "",
            "line_items": [{"id": f"{oid}-{k}-{q}", "sku_id": i["model_id"] or i["item_id"], "product_id": i["item_id"],
                            "product_name": i["item_name"], "sku_name": i["model_name"], "seller_sku": i["model_sku"] or i["item_sku"],
                            "sale_price": str(i["model_discounted_price"])}
                           for k, i in enumerate(items) for q in range(i["model_quantity_purchased"])]}

    # Shopee
    def shopee(self, req: httpx.Request) -> httpx.Response:
        q = {k: v[0] for k, v in parse_qs(urlparse(str(req.url)).query).items()}
        path = req.url.path.removeprefix("/api/v2/")
        body = json.loads(req.content) if req.content[:1] == b"{" else {}
        self.calls.append((path, q, body))
        sid = int(q.get("shop_id") or 0)
        fn = getattr(self, "s_" + path.replace("/", "_"), None)
        if fn is None:
            return httpx.Response(200, json={"error": "error_not_found", "message": f"tidak ada di demo: {path}"})
        r = fn(sid, q, body)
        return r if isinstance(r, httpx.Response) else httpx.Response(200, json={"error": "", "response": r})

    def s_shop_get_shop_info(self, sid, q, b):
        return httpx.Response(200, json={"error": "", "shop_name": self.SHOPEE[sid], "region": "ID"})

    def s_order_get_order_list(self, sid, q, b):
        f, a, z = q["time_range_field"], int(q["time_from"]), int(q["time_to"])
        assert z - a <= 15 * 86400
        return {"more": False, "next_cursor": "", "order_list": [{"order_sn": k} for k, o in self.orders[sid].items() if a <= o[f] <= z]}

    def s_order_get_order_detail(self, sid, q, b):
        return {"order_list": [self.orders[sid][x] for x in q["order_sn_list"].split(",") if x in self.orders[sid]]}

    def s_logistics_get_tracking_number(self, sid, q, b):
        return {"tracking_number": self.tracking.get(q["order_sn"], "")}

    def s_logistics_get_shipping_parameter(self, sid, q, b):
        o = self.orders[sid][q["order_sn"]]
        need = {"pickup": ["address_id", "pickup_time_id"]}
        if "nstant" not in o["shipping_carrier"]:
            need["dropoff"] = []
        return {"info_needed": need, "dropoff": {"branch_list": None}, "pickup": {"address_list": [
            {"address_id": 11, "address_flag": ["return_address"], "time_slot_list": [{"pickup_time_id": "x"}]},
            {"address_id": 12, "address_flag": ["default_address", "pickup_address"],
             "time_slot_list": [{"pickup_time_id": "pagi"}, {"pickup_time_id": "sore", "flags": ["recommended"]}]}]}}

    def s_logistics_ship_order(self, sid, q, b):
        o = self.orders[sid][b["order_sn"]]
        if o["order_status"] not in ("READY_TO_SHIP", "RETRY_SHIP"):
            return httpx.Response(200, json={"error": "logistics.error_status", "message": "Order status does not support ship"})
        o["order_status"], o["update_time"] = "PROCESSED", int(time.time())
        self.tracking[o["order_sn"]] = "CTHID" + o["order_sn"][-5:].zfill(10)
        return {}

    def s_logistics_get_shipping_document_parameter(self, sid, q, b):
        return {"result_list": [{"order_sn": o["order_sn"], "package_number": o.get("package_number"),
                                 "suggest_shipping_document_type": "NORMAL_AIR_WAYBILL",
                                 "selectable_shipping_document_type": ["NORMAL_AIR_WAYBILL", "THERMAL_AIR_WAYBILL"]} for o in b["order_list"]]}

    def s_logistics_create_shipping_document(self, sid, q, b):
        assert all(o["tracking_number"] == self.tracking[o["order_sn"]] for o in b["order_list"])
        return {"result_list": [{"order_sn": o["order_sn"], "package_number": o.get("package_number")} for o in b["order_list"]]}

    def s_logistics_get_shipping_document_result(self, sid, q, b):
        out = []
        for o in b["order_list"]:
            n = self.docs[o["order_sn"]] = self.docs.get(o["order_sn"], 0) + 1
            out.append({"order_sn": o["order_sn"], "package_number": o.get("package_number"), "status": "READY" if n > 1 else "PROCESSING"})
        return {"result_list": out}

    def s_logistics_download_shipping_document(self, sid, q, b):
        from .resi import merge_pdfs

        kinds = {self.orders[sid][o["order_sn"]]["shipping_carrier"] for o in b["order_list"]}
        assert len(kinds) == 1, "satu berkas satu kurir"
        return httpx.Response(200, content=merge_pdfs([label_pdf(
            f"CONTOH RESI - BUKAN UNTUK DIKIRIM\n\n{kinds and next(iter(kinds))}\nResi: {self.tracking[o['order_sn']]}\n"
            f"Pesanan: {o['order_sn']}") for o in b["order_list"]]), headers={"content-type": "application/pdf"})

    def s_payment_get_escrow_detail_batch(self, sid, q, b):
        out = []
        for sn in b["order_sn_list"]:
            o = self.orders[sid].get(sn)
            if not o:
                continue
            sales = sum(i["model_discounted_price"] * i["model_quantity_purchased"] for i in o["item_list"])
            fee = {"commission_fee": round(sales * .08), "service_fee": round(sales * .055), "seller_order_processing_fee": 1250,
                   "order_ams_commission_fee": round(sales * .03) if int(sn[-2:]) % 5 == 0 else 0}
            back = sales if sn.endswith("77") else 0
            out.append({"escrow_detail": {"order_sn": sn, "buyer_user_name": o["buyer_username"], "order_income": {
                "escrow_amount": sales - sum(fee.values()) - back, "seller_return_refund": -back, **fee}}})
        return out

    def s_ads_get_all_cpc_ads_daily_performance(self, sid, q, b):
        a, z = (datetime.strptime(q[k], "%d-%m-%Y") for k in ("start_date", "end_date"))
        assert (z - a).days < 31
        rows = []
        while a <= z:
            rng = random.Random(f"{sid}{a:%Y%m%d}")
            spend = rng.randint(18, 42) * 1000 if sid == 9001 else rng.randint(6, 16) * 1000
            rows.append({"date": f"{a:%d-%m-%Y}", "impression": spend // 6, "clicks": spend // 420, "expense": spend,
                         "broad_gmv": spend * rng.uniform(4, 9), "broad_order": rng.randint(1, 8), "direct_gmv": spend * 3})
            a += timedelta(days=1)
        return rows

    def s_returns_get_return_list(self, sid, q, b):
        a, z = int(q["update_time_from"]), int(q["update_time_to"])
        assert z - a <= 15 * 86400
        rows = []
        for i, (sn, o) in enumerate(self.orders[sid].items()):
            at = o["create_time"] + 5 * 86400
            if i % 41 == 7 and o["order_status"] == "COMPLETED" and a <= at <= z:
                x = o["item_list"][0]
                rows.append({"return_sn": "R" + sn, "order_sn": sn, "status": "REQUESTED" if time.time() - at < 6 * 86400 else "REFUND_PAID",
                             "text_reason": "Barang kurang satu", "refund_amount": x["model_discounted_price"], "create_time": at,
                             "due_date": at + 3 * 86400, "tracking_number": "",
                             "item": [{"name": x["item_name"], "variation_sku": x["model_sku"], "item_sku": x["item_sku"], "amount": 1}]})
        return {"more": False, "return": rows}

    def s_product_get_item_list(self, sid, q, b):
        return {"item": [{"item_id": p[0]} for p in PRODUCTS], "has_next_page": False, "next_offset": 0}

    def s_product_get_item_base_info(self, sid, q, b):
        ids = {int(x) for x in q["item_id_list"].split(",")}
        return {"item_list": [{"item_id": p[0], "item_name": p[1], "item_sku": f"P{p[0]}", "has_model": bool(p[2]),
                               "price_info": [{"current_price": p[3]}],
                               "stock_info_v2": {"summary_info": {"total_available_stock": 0 if p[0] == 106 else 240}}} for p in PRODUCTS if p[0] in ids]}

    def s_product_get_model_list(self, sid, q, b):
        p = next(p for p in PRODUCTS if p[0] == int(q["item_id"]))
        return {"model": [{"model_id": p[0] * 10 + i + 1, "model_name": v[0], "model_sku": v[1], "price_info": [{"current_price": p[3]}],
                           "stock_info_v2": {"summary_info": {"total_available_stock": 9 + 57 * i}}} for i, v in enumerate(p[2])]}

    # TikTok
    def tiktok(self, req: httpx.Request) -> httpx.Response:
        q = {k: v[0] for k, v in parse_qs(urlparse(str(req.url)).query).items()}
        path = req.url.path
        body = json.loads(req.content) if req.content[:1] == b"{" else {}
        self.calls.append((path, q, body))

        def ok(d):
            return httpx.Response(200, json={"code": 0, "message": "Success", "data": d})

        if path.endswith("/orders/search"):
            f = "create_time" if "create_time_ge" in body else "update_time"
            return ok({"orders": [o for o in self.tt.values() if body[f + "_ge"] <= o[f] < body[f + "_lt"]]})
        if path == "/order/202309/orders":
            return ok({"orders": [self.tt[i] for i in q["ids"].split(",") if i in self.tt]})
        parts = path.strip("/").split("/")
        by_pack = {o["packages"][0]["id"]: o for o in self.tt.values()}
        if parts[0] == "fulfillment" and parts[-1] == "ship":
            o = by_pack[parts[3]]
            o["status"], o["update_time"], o["tracking_number"] = "AWAITING_COLLECTION", int(time.time()), "TTJT" + parts[3]
            return ok({})
        if parts[0] == "fulfillment" and parts[-1] == "shipping_documents":
            return ok({"doc_url": f"https://files.tiktok.example/{parts[3]}.pdf", "tracking_number": by_pack[parts[3]]["tracking_number"]})
        if req.url.host == "files.tiktok.example":
            return httpx.Response(200, content=label_pdf(f"CONTOH RESI TIKTOK - BUKAN UNTUK DIKIRIM\n\n{parts[0]}"))
        if parts[0] == "finance":
            o = self.tt[parts[3]]
            t = float(o["payment"]["total_amount"])
            if o["status"] != "COMPLETED":
                return ok({"total_count": 0})
            return ok({"total_count": 1, "settlement_amount": str(round(t * .86)), "fee_and_tax_amount": str(round(-t * .14)), "shipping_cost_amount": "0",
                       "revenue_amount": str(t), "sku_transactions": [{}]})
        return httpx.Response(200, json={"code": 1, "message": f"tidak ada di demo: {path}"})


def demo_market(sm, fake: FakeMarket | None = None):
    """(ShopeeApp, TikTokApp, MarketSync) yang tersambung ke FakeMarket, dengan toko contoh sudah terhubung."""
    from ..shopee.client import ShopeeApp
    from ..tiktok.client import TikTokApp
    from .sync import MarketSync
    from .vault import ShopVault

    fake = fake or FakeMarket()
    vault = ShopVault(sm, Fernet.generate_key().decode())
    sp = ShopeeApp(1, "kunci-contoh", vault)
    sp.http = httpx.AsyncClient(transport=httpx.MockTransport(fake.shopee))
    tt = TikTokApp("app-contoh", "rahasia-contoh", "1", vault)
    tt.http = httpx.AsyncClient(transport=httpx.MockTransport(fake.tiktok))
    exp = time.time() + 30 * 86400
    tok = {"access_token": "contoh", "refresh_token": "contoh", "expire_at": exp}
    for sid, name in fake.SHOPEE.items():
        vault.save_shop("shopee", sid, tok, expire_at=exp, name=name, region="ID")
    for sid, name in fake.TIKTOK.items():
        vault.save_shop("tiktok", sid, tok, expire_at=exp, name=name, region="ID", seller_id="contoh", cipher="c")
    return sp, tt, MarketSync(sm, vault, sp, tt)


async def seed_demo(sm, market) -> None:
    """Isi semua halaman dengan data contoh: pesanan 75 hari, dana, iklan, retur, stok, HPP, dan biaya usaha."""
    from ..db import BizCost, SkuCost

    await market.run_once()
    await market.extras.run_backfill(60)
    for shop in market.extras.shops():
        for _ in range(8 if shop.platform == "shopee" else 4):
            await market.extras.refresh("dana", shop)
    for kind in ("iklan", "retur", "stok"):
        await market.extras.refresh_all(kind)
    today = datetime.now(WIB).date()
    with sm() as s:
        for iid, _, variants, _, cost in PRODUCTS:
            for sku in [v[1] for v in variants] or [f"P{iid}"]:
                if sku != "CN-TI-7":  # satu kode sengaja tanpa HPP supaya peringatannya terlihat
                    s.add(SkuCost(sku=sku, cost=cost))
        s.add(BizCost(name="Gaji packing", amount=1500000, kind="bulanan", start_day=(today - timedelta(days=200)).isoformat()))
        s.add(BizCost(name="Kemasan", amount=9000, kind="harian", start_day=(today - timedelta(days=200)).isoformat()))
        s.commit()
