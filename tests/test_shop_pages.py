"""Pesanan & resi, Performa, Laba, Iklan, Retur, Stok. Server Shopee dan TikTok tiruan (livehost/market/demo.py)."""

import asyncio
import io
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import select

from livehost.dashboard.app import Ctx, create_app, hash_password
from livehost.db import AdminUser, AuditLog, BizCost, MarketShop, Order, SkuCost, as_utc, utcnow
from livehost.market import analytics
from livehost.market.demo import FakeMarket, demo_market
from livehost.market.extras import WIB, shopee_income, tiktok_income
from livehost.market.resi import ResiError, ship_type, shipping_detail, stage
from livehost.show.orchestrator import EventBus


@pytest.fixture
def shop(settings, sm, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-uji"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    fake = FakeMarket(days=4, per_day=5)
    sp, tt, market = demo_market(sm, fake)
    market.desk.step_sec = 0.01
    app = create_app(Ctx(settings, sm, EventBus(), None, sp, market, tt))
    with sm() as s:
        s.add(AdminUser(username="rina", name="Rina", role="admin", password_hash=hash_password("rahasia-uji")))
        s.add(AdminUser(username="gudang", name="Gudang", role="packing", password_hash=hash_password("rahasia-uji")))
        s.commit()
    asyncio.run(market.run_once())

    def client(user="admin"):
        c = TestClient(app)
        assert c.post("/api/login", json={"username": user, "password": "rahasia-uji"}).status_code == 200
        return c

    client.fake, client.market, client.sm = fake, market, sm
    return client


def rows(c, **want):
    return [r for r in c.get("/api/resi").json()["rows"] if all(r[k] == v for k, v in want.items())]


def test_list_is_sorted_by_deadline_and_has_only_active_orders(shop):
    got = shop().get("/api/resi").json()
    due = [r["ship_by"] for r in got["rows"]]
    assert due == sorted(due) and len(due) > 10
    assert {r["stage"] for r in got["rows"]} == {"kirim", "cetak"}
    assert {r["platform"] for r in got["rows"]} == {"shopee", "tiktok"}
    assert "phone" not in str(got) and "address" not in str(got)


def test_arrange_then_print_from_several_shops(shop):
    c = shop("gudang")  # Super Admin 1 mengerjakan halaman ini
    todo = [r for r in rows(c, stage="kirim") if r["type"] != "instant"]
    keys = [r["key"] for r in todo][:12]
    assert len({r["shop_id"] for r in todo[:12]}) >= 2
    r = c.post("/api/resi/arrange", json={"orders": keys, "method": "dropoff"}).json()["results"]
    assert [x["key"] for x in r] == keys and all(x["ok"] and x["tracking_number"] for x in r)
    ship = [b for p, _, b in shop.fake.calls if p == "logistics/ship_order"]
    assert ship and all(b["dropoff"] == {} and "pickup" not in b for b in ship)
    assert {x["stage"] for x in c.get("/api/resi").json()["rows"] if x["key"] in keys} == {"cetak"}

    p = c.post("/api/resi/labels", json={"orders": keys}).json()
    assert all(x["ok"] for x in p["results"])
    pdf = c.get(p["pdf"])
    assert pdf.headers["content-type"] == "application/pdf" and pdf.headers["cache-control"] == "no-store"
    assert len(PdfReader(io.BytesIO(pdf.content)).pages) == len(keys)
    assert {x["stage"] for x in c.get("/api/resi").json()["rows"] if x["key"] in keys} == {"selesai"}
    assert shop("rina").get(p["pdf"]).status_code == 404  # berkas berisi alamat: hanya untuk yang mencetak
    assert c.post("/api/resi/unprint", json={"orders": keys[:1]}).json()["changed"] == 1
    with shop.sm() as s:
        acts = [a.action for a in s.scalars(select(AuditLog)) if a.username == "gudang"]
    assert {"atur pengiriman", "cetak resi", "tandai resi belum dicetak"} <= set(acts)


def test_pickup_uses_pickup_address_and_recommended_slot(shop):
    c = shop()
    key = rows(c, stage="kirim", platform="shopee")[0]["key"]
    assert c.post("/api/resi/arrange", json={"orders": [key], "method": "pickup"}).json()["results"][0]["ok"]
    body = [b for p, _, b in shop.fake.calls if p == "logistics/ship_order"][0]
    assert body["pickup"] == {"address_id": 12, "pickup_time_id": "sore"}


def test_method_the_courier_refuses_is_reported_not_swapped(shop):
    c = shop()
    key = rows(c, stage="kirim", type="instant")[0]["key"]
    r = c.post("/api/resi/arrange", json={"orders": [key], "method": "dropoff"}).json()["results"][0]
    assert not r["ok"] and "pickup kurir" in r["error"]
    assert not [1 for p, *_ in shop.fake.calls if p == "logistics/ship_order"]


def test_order_cancelled_meanwhile_is_not_shipped(shop):
    c = shop()
    key = rows(c, stage="kirim", platform="shopee")[0]["key"]
    next(o for d in shop.fake.orders.values() for o in d.values() if o["order_sn"] == key)["order_status"] = "CANCELLED"
    r = c.post("/api/resi/arrange", json={"orders": [key], "method": "pickup"}).json()["results"][0]
    assert not r["ok"] and "tidak perlu dikirim" in r["error"]
    assert not [1 for p, *_ in shop.fake.calls if p == "logistics/ship_order"]
    assert key not in [x["key"] for x in c.get("/api/resi").json()["rows"]]


def test_double_click_ships_once(shop):
    key = rows(shop(), stage="kirim", platform="shopee")[0]["key"]
    desk = shop.market.desk

    async def twice():
        return await asyncio.gather(desk.arrange([key], "pickup"), desk.arrange([key], "pickup"))

    a, b = asyncio.run(twice())
    assert [a[0]["ok"], b[0]["ok"]] == [True, False] and "sedang diproses" in b[0]["error"]
    assert len([1 for p, *_ in shop.fake.calls if p == "logistics/ship_order"]) == 1


@pytest.mark.parametrize("arrived", [True, False])
def test_no_answer_from_shopee_is_checked_not_repeated(shop, monkeypatch, arrived):
    key = rows(shop(), stage="kirim", platform="shopee")[0]["key"]
    real, sent = shop.fake.s_logistics_ship_order, []

    def lost(sid, q, b):
        sent.append(b)
        if arrived:
            real(sid, q, b)
        raise httpx.ReadTimeout("diam")

    monkeypatch.setattr(shop.fake, "s_logistics_ship_order", lost)
    r = asyncio.run(shop.market.desk.arrange([key], "pickup"))[0]
    assert r["ok"] is arrived and len(sent) == 1
    if not arrived:
        assert "belum pasti" in r["error"]


def test_one_failing_shop_does_not_stop_the_others(shop, monkeypatch):
    c = shop()
    a = rows(c, stage="kirim", shop_id="9001")[0]["key"]
    b = rows(c, stage="kirim", shop_id="tt1")[0]["key"]
    shop.market.vault.set_status("shopee", "9001", "perlu_login", "habis")
    r = {x["key"]: x for x in c.post("/api/resi/arrange", json={"orders": [a, b, "tidak-ada"], "method": "pickup"}).json()["results"]}
    assert "dihubungkan ulang" in r[a]["error"] and r[b]["ok"] and "tidak ditemukan" in r["tidak-ada"]["error"]


def test_label_waits_for_tracking_and_says_so(shop, monkeypatch):
    c = shop()
    key = rows(c, stage="cetak", platform="shopee")[0]["key"]
    monkeypatch.setattr(shop.fake, "s_logistics_get_tracking_number", lambda *a: {"tracking_number": ""})
    shop.market.desk.wait_sec = 0.05
    r = c.post("/api/resi/labels", json={"orders": [key]}).json()
    assert r["pdf"] is None and "belum mengeluarkan nomor resi" in r["results"][0]["error"]
    assert rows(c, key=key)[0]["stage"] == "cetak"  # gagal cetak tidak dihitung sudah dicetak
    todo = rows(c, stage="kirim")[0]["key"]
    assert "Atur pengirimannya dulu" in c.post("/api/resi/labels", json={"orders": [todo]}).json()["results"][0]["error"]


def test_broken_file_is_not_marked_printed(shop, monkeypatch):
    c = shop()
    key = rows(c, stage="cetak", platform="shopee")[0]["key"]
    monkeypatch.setattr(shop.fake, "s_logistics_download_shipping_document",
                        lambda *a: httpx.Response(200, json={"error": "logistics.package_print_failed", "message": "gagal"}))
    r = c.post("/api/resi/labels", json={"orders": [key]}).json()
    assert r["pdf"] is None and "gagal" in r["results"][0]["error"] and rows(c, key=key)[0]["stage"] == "cetak"


def test_shipping_detail_refuses_what_it_cannot_fill():
    with pytest.raises(ResiError, match="cabang"):
        shipping_detail({"info_needed": {"dropoff": ["branch_id"]}, "dropoff": {"branch_list": [{"branch_id": 1}, {"branch_id": 2}]}}, "dropoff")
    assert shipping_detail({"info_needed": {"dropoff": ["branch_id"]}, "dropoff": {"branch_list": [{"branch_id": 5}]}}, "dropoff") == {"branch_id": 5}
    with pytest.raises(ResiError, match="Alamat pickup"):
        shipping_detail({"info_needed": {"pickup": ["address_id"]}, "pickup": {"address_list": []}}, "pickup")
    assert shipping_detail({"info_needed": {"pickup": []}}, "pickup") == {}


def test_types_and_stages():
    assert [ship_type(x) for x in ("SPX Standard", "GrabExpress Instant", "SPX Sameday", "J&T Cargo", None)] == ["reguler", "instant", "instant", "kargo", "reguler"]
    o = Order(order_sn="a", status="READY_TO_SHIP")
    assert stage(o) == "kirim"
    o.arranged_at = utcnow()
    assert stage(o) == "cetak"  # sudah diatur, status platform belum menyusul
    o.status = "RETRY_SHIP"
    assert stage(o) == "kirim"
    o.status = "SHIPPED"
    assert stage(o) is None


# Performa dan laba: angka dihitung tangan
def order(s, sn, day, price, qty=1, status="COMPLETED", sku="A", shop="9001", income=None, hour=12):
    s.add(Order(order_sn=sn, platform="shopee", shop_id=shop, status=status, total_amount=price * qty + 9000,
                create_time=datetime(day.year, day.month, day.day, hour, tzinfo=WIB).astimezone(timezone.utc),
                items=[{"item_id": 1, "model_id": 0, "name": "Kuku", "variant": "", "sku": sku, "qty": qty, "price": price}], income=income))


def test_performance_numbers_and_comparison(sm):
    d = date(2026, 12, 20)
    with sm() as s:
        order(s, "a", d, 10000, 2)
        order(s, "b", d, 30000, hour=23)  # 23.00 WIB masih hari yang sama walau UTC-nya jam 16
        order(s, "c", d, 50000, status="CANCELLED")
        order(s, "d", d, 70000, status="UNPAID")
        order(s, "e", d - timedelta(days=1), 25000, hour=0)
        s.commit()
    r = analytics.performance(sm, d, d, None, None, {}, datetime(2026, 12, 1, tzinfo=WIB))
    assert r["now"] == {"omzet": 50000, "pesanan": 2, "pcs": 3, "batal": 1, "rata": 25000, "batal_persen": 33.3}
    assert r["comparable"] and r["prev"]["omzet"] == 25000 and r["up"][0]["diff"] == 25000
    half = analytics.performance(sm, d, d, None, None, {}, datetime(2026, 12, 20, tzinfo=WIB))
    assert half["complete"] and not half["comparable"] and half["prev"] is None and half["up"] == []


def test_profit_adds_up_and_leaves_out_what_is_unknown(sm):
    d = date(2026, 12, 20)
    with sm() as s:
        order(s, "a", d, 100000, 2, income={"net": 170000, "fees": {"Biaya administrasi": 16000, "Biaya layanan": 11000}, "refund": 0})
        order(s, "b", d, 50000, sku="B", income={"net": 0, "fees": {}, "refund": 50000})
        order(s, "c", d, 40000)  # rincian dana belum ada
        s.add(SkuCost(sku="A", cost=30000))
        s.add(BizCost(name="Gaji", amount=3100000, kind="bulanan", start_day="2026-12-01"))
        s.add(BizCost(name="Kemasan", amount=5000, kind="sekali", start_day="2026-12-20"))
        s.commit()
        from livehost.db import AdSpend
        s.add(AdSpend(platform="shopee", shop_id="9001", day="2026-12-20", expense=10000, gmv=50000))
        s.commit()
    r = analytics.profit(sm, d, d, None, None, 11)
    t = r["totals"]
    assert (t["sales"], t["fees"], t["refund"], t["net"]) == (250000, 30000, 50000, 170000)
    assert t["sales"] - t["fees"] - t["refund"] == t["net"]
    assert sum(f["amount"] for f in r["fees"]) == t["fees"] and {"name": "Ongkir, subsidi, dan lainnya", "amount": 3000} in r["fees"]
    assert (t["hpp"], round(t["ads"]), t["biz"]) == (60000, 11100, 105000)
    assert round(t["profit"]) == 170000 - 60000 - 11100 - 105000
    assert r["waiting"] == {"orders": 1, "sales": 40000} and r["no_cost"] == {"skus": 1, "pcs": 1}
    one = analytics.profit(sm, d, d, "shopee", "9001", 11)
    assert one["totals"]["biz"] == 0 and not one["biz_included"]


def test_income_parsing():
    assert shopee_income({"order_income": {}}) is None
    r = shopee_income({"order_income": {"escrow_amount": 80, "commission_fee": 10, "delivery_seller_protection_fee_premium_amount": 1,
                                        "shipping_seller_protection_fee_amount": 2, "seller_return_refund": -7}})
    assert r == {"net": 80.0, "fees": {"Biaya administrasi": 10.0, "Proteksi pengiriman": 3.0}, "refund": 7.0}
    assert tiktok_income({"total_count": 0}) is None
    assert tiktok_income({"settlement_amount": "86", "fee_and_tax_amount": "-14", "total_count": 1})["fees"] == {"Biaya dan pajak TikTok": 14.0}


def test_extras_fill_profit_ads_returns_and_stock(shop):
    c = shop()
    for kind in ("dana", "iklan", "retur", "stok"):
        r = c.post(f"/api/data/{kind}/refresh").json()
        assert r["ok"] == r["shops"] and not r["errors"], (kind, r)
    d2 = datetime.now(WIB).date()
    q = {"date_from": (d2 - timedelta(days=3)).isoformat(), "date_to": d2.isoformat()}
    r = c.get("/api/laba", params=q).json()
    assert r["totals"]["sales"] > 0 and r["totals"]["ads"] > 0 and r["complete"]
    assert r["waiting"]["orders"] == sum(1 for o in shop.fake.tt.values())  # TikTok baru ada setelah dana cair
    assert abs(sum(x["profit"] for x in r["daily"]) - r["totals"]["profit"]) < 1
    tx = c.get("/api/laba/transaksi", params=q).json()
    assert tx["total"] == len(tx["rows"]) and abs(sum(x.get("sales", 0) for x in tx["rows"] if x["ready"]) - r["totals"]["sales"]) < 1
    ads = c.get("/api/iklan", params=q).json()
    assert ads["totals"]["roas"] > 1 and len(ads["daily"]) == 4 and len(ads["shops"]) == 2
    stok = c.get("/api/stok").json()["rows"]
    assert stok[0]["stock"] == 0 and any(x["days_left"] for x in stok)
    assert c.get("/api/stok", params={"shop": "9001", "platform": "shopee"}).json()["rows"].__len__() * 2 == len(stok)


def test_missing_permission_is_explained(shop, monkeypatch):
    monkeypatch.setattr(shop.fake, "s_ads_get_all_cpc_ads_daily_performance",
                        lambda *a: httpx.Response(200, json={"error": "error_permission", "message": "no permission"}))
    c = shop()
    r = c.post("/api/data/iklan/refresh").json()
    assert r["ok"] == 0 and "Toko Contoh Kuku: App belum punya izin" in r["errors"][0]
    assert c.get("/api/iklan").json()["errors"] and c.get("/api/resi").status_code == 200


def test_roles(shop):
    pack, admin = shop("gudang"), shop("rina")
    for path in ("/api/performa", "/api/laba", "/api/iklan", "/api/retur", "/api/stok", "/api/laba/hpp"):
        assert pack.get(path).status_code == 403, path
    for path in ("/api/laba", "/api/laba/transaksi", "/api/laba/hpp", "/api/laba/biaya", "/api/iklan"):
        assert admin.get(path).status_code == 403, path
    for path in ("/api/performa", "/api/retur", "/api/stok", "/api/resi"):
        assert admin.get(path).status_code == 200, path
    assert admin.post("/api/data/dana/refresh").status_code == 403
    assert admin.put("/api/laba/hpp", json={"sku": "A", "cost": 1}).status_code == 403


def test_costs_are_validated_and_saved(shop):
    c = shop()
    assert c.put("/api/laba/hpp", json={"sku": "KT-ALM-NP", "cost": 11000}).json()["ok"]
    assert next(x for x in c.get("/api/laba/hpp").json() if x["sku"] == "KT-ALM-NP")["cost"] == 11000
    assert c.put("/api/laba/hpp", json={"sku": "KT-ALM-NP", "cost": -1}).status_code == 400
    c.put("/api/laba/hpp", json={"sku": "KT-ALM-NP", "cost": None})
    assert next(x for x in c.get("/api/laba/hpp").json() if x["sku"] == "KT-ALM-NP")["cost"] is None
    ok = {"name": "Sewa", "amount": 2000000, "kind": "bulanan", "start_day": "2026-12-01"}
    row = c.post("/api/laba/biaya", json=ok).json()
    for bad in ({"amount": 0}, {"kind": "tahunan"}, {"name": "  "}, {"end_day": "2026-11-01"}):
        assert c.post("/api/laba/biaya", json={**ok, **bad}).status_code == 400, bad
    assert c.delete(f"/api/laba/biaya/{row['id']}").json()["ok"] and c.get("/api/laba/biaya").json()["rows"] == []
    assert c.put("/api/laba/ppn", json={"percent": 12}).json()["ok"] and c.get("/api/laba/biaya").json()["vat"] == 12
    assert c.get("/api/performa", params={"date_from": "2020-01-01", "date_to": "2026-01-01"}).status_code == 400
    assert c.get("/api/performa", params={"date_from": "2026-01-02", "date_to": "2026-01-01"}).status_code == 400


def test_history_is_fetched_back_and_coverage_recorded(settings, sm):
    fake = FakeMarket(days=40, per_day=2)
    _, _, market = demo_market(sm, fake)

    async def go():
        await market.run_once()
        first = market.extras.coverage()
        assert timedelta(days=14) < utcnow() - first < timedelta(days=16)
        with sm() as s:
            before = len(list(s.scalars(select(Order))))
        await market.extras.run_backfill(30)
        with sm() as s:
            return before, len(list(s.scalars(select(Order))))

    before, after = asyncio.run(go())
    assert after > before
    st = market.extras.backfill
    assert not st["running"] and st["done"] == st["total"] == 3 and st["error"] is None
    assert utcnow() - market.extras.coverage() > timedelta(days=28)


def test_gap_after_long_disconnect_resets_coverage(sm):
    _, _, market = demo_market(sm, FakeMarket(days=2))
    old = utcnow() - timedelta(days=60)
    with sm() as s:
        for m in s.scalars(select(MarketShop)):
            m.history_from, m.last_sync_at = old, utcnow() - timedelta(days=30)
        s.commit()
    asyncio.run(market.run_once())
    with sm() as s:
        assert all(utcnow() - as_utc(m.history_from) < timedelta(days=16) for m in s.scalars(select(MarketShop)))
