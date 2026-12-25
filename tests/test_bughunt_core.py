"""Uji regresi untuk temuan pemeriksaan inti live, integrasi marketplace, dan log (Desember 2026)."""
import asyncio
import io
import logging
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.fernet import Fernet

from livehost.brain.validator import validate
from livehost.db import make_sessionmaker
from livehost.kb.store import KnowledgeBase
from livehost.kb.sync import seed_demo_kb
from livehost.market.sync import MarketSync, needs_login
from livehost.market.vault import DISCONNECTED, NEEDS_LOGIN, ShopVault
from livehost.shopee.client import ShopeeApp, ShopeeError
from livehost.textutil import extract_numbers, speakable, spoken_name
from livehost.tiktok.orders import STATUS as TT_STATUS


@pytest.fixture
def pack(tmp_path):
    sm = make_sessionmaker(f"sqlite:///{tmp_path}/kb.db")
    seed_demo_kb(sm)
    return KnowledgeBase(sm, 900).facts_for_comment("kaos hitam berapa", None)


@pytest.mark.parametrize("text, comment", [
    ("Kak rina, kaos hitam L harganya Rp10.000 aja", ""),       # angka voucher dipakai sebagai harga
    ("Kak rina, kaos hitam L harganya Rp79.000", ""),           # harga normal seperti harga sekarang
    ("Kak rina, kaos hitam L cuma lima puluh ribu", ""),        # angka dieja
    ("Kak rina, kaos hitam cuma goceng", ""),                   # slang
    ("Kak rina, iya kaos hitam 5rb aja", "kaos hitam 5rb kan?"),  # angka dari penonton
    ("Kak rina, sisa 3 lagi", ""),                              # 3 dari "3 hari" retur
    ("Kak rina, kaosnya ampuh meredakan gatal", ""),
    ("Kak rina, diskon dua puluh persen", ""),
])
def test_validator_blocks_bypasses(pack, text, comment):
    assert not validate(text, pack, comment=comment).ok


@pytest.mark.parametrize("text", ["Kak rina, harga kaos Rp 59.000", "Kak rina, harga 59rb",
                                  "Kak rina, harga Rp 59.000,00", "Kak rina, harga normalnya Rp79.000, sekarang Rp59.000"])
def test_validator_allows_true_prices(pack, text):
    assert validate(text, pack).ok, validate(text, pack).reasons


def test_numbers_and_speech():
    assert (25000.0, "number") in extract_numbers("Rp25.000,00")
    assert (50000.0, "number") in extract_numbers("lima puluh ribu") and (5000.0, "number") in extract_numbers("goceng")
    assert (20.0, "percent") in extract_numbers("dua puluh persen")
    assert speakable("59rb") == "lima puluh sembilan ribu"
    assert speakable("1,5jt") == "satu koma lima juta"
    assert "," not in speakable("Rp25.000,00")
    assert spoken_name("harga_semua_5rb") == "semua" and spoken_name("diskon90persen") == "kak"


def test_needs_login_ignores_transient_errors():
    assert needs_login(ShopeeError("/api/v2/auth/access_token/get", "error_auth", "Invalid refresh_token"))
    assert not needs_login(ShopeeError("/api/v2/auth/access_token/get", "error_server", "server busy"))
    assert not needs_login(ShopeeError("/api/v2/auth/access_token/get", "error_param", "too many requests, rate limit"))
    assert not needs_login(ShopeeError("/api/v2/order/get_order_list", "error_auth", "x"))


def test_tiktok_on_hold_is_not_to_ship():
    assert TT_STATUS["ON_HOLD"] == "ON_HOLD" and TT_STATUS["PARTIALLY_SHIPPING"] == "READY_TO_SHIP"


def _vault(tmp_path):
    sm = make_sessionmaker(f"sqlite:///{tmp_path}/t.db")
    return sm, ShopVault(sm, Fernet.generate_key().decode())


def test_live_shop_is_pinned_and_refresh_cannot_revive_disconnect(tmp_path):
    sm, v = _vault(tmp_path)
    tok = {"access_token": "a", "refresh_token": "r", "expire_at": time.time() + 9999}
    v.save_shop("shopee", 111, tok, expire_at=tok["expire_at"])
    v.save_shop("shopee", 222, dict(tok, access_token="b"), expire_at=tok["expire_at"])
    c = ShopeeApp(1, "k", v).live_client()
    assert c.tokens.load().shop_id == 111
    v.set_status("shopee", 111, NEEDS_LOGIN, "x")
    assert c.tokens.load().shop_id == 111  # tidak pindah diam-diam ke toko 222
    v.set_status("shopee", 222, DISCONNECTED, "diputus")
    from livehost.shopee.client import DbTokenStore, ShopTokens
    DbTokenStore(v, 222).save(ShopTokens("baru", "rt2", time.time() + 9999, 222))
    assert v.get("shopee", 222).status == DISCONNECTED


def test_tracking_backfill_only_for_own_shop(tmp_path):
    from livehost.tiktok.orders import upsert_tiktok_orders

    sm, vault = _vault(tmp_path)
    calls = []

    def handler(req):
        q = {k: x[0] for k, x in parse_qs(urlparse(str(req.url)).query).items()}
        calls.append((req.url.path, q.get("order_sn")))
        if req.url.path == "/api/v2/order/get_order_list":
            return httpx.Response(200, json={"error": "", "response": {"order_list": [], "more": False}})
        return httpx.Response(200, json={"error": "", "response": {}})

    app = ShopeeApp(1, "k", vault)
    app.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    vault.save_shop("shopee", 555, {"access_token": "a", "refresh_token": "r", "expire_at": time.time() + 9999},
                    expire_at=time.time() + 9999)
    upsert_tiktok_orders(sm, "tt1", [{"id": "999", "status": "AWAITING_COLLECTION", "line_items": []}])
    ms = MarketSync(sm, vault, shopee=app)
    asyncio.run(ms.run_once())
    assert not any(sn and "tiktok" in sn for _, sn in calls)
    assert vault.get("shopee", 555).last_error is None


def test_compositor_error_stops_live(monkeypatch):
    import livehost.media.compositor as cm

    class P:
        def __init__(self, n):
            self.stdout, self.stdin = io.BytesIO(b"\0" * n), io.BytesIO()

        def kill(self):
            pass

        def wait(self, timeout=None):
            pass

    c = cm.Compositor("x", 32, 32, 25, "1k")
    c._decoder = lambda src, extra=None: P(32 * 32 * 3 * 50)
    c._encoder = lambda url: P(0)
    monkeypatch.setattr(cm, "compose_frame", lambda *a, **k: (_ for _ in ()).throw(ValueError("rusak")))
    fails = []
    c.on_failure = fails.append
    c.start("rtmp://x")
    for _ in range(50):
        if fails:
            break
        time.sleep(0.05)
    assert fails and "rusak" in fails[0]


def test_httpx_urls_not_logged():
    from livehost import main as m

    m.logging.getLogger("httpx").setLevel(logging.NOTSET)
    try:
        m.main(["--help"])
    except SystemExit:
        pass
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


def test_kb_sync_drops_delisted_products_and_ended_vouchers(tmp_path):
    from livehost.db import Product, Promo, Variant
    from livehost.kb.sync import sync_from_shopee

    sm = make_sessionmaker(f"sqlite:///{tmp_path}/kb.db")
    with sm() as s:
        s.add_all([Product(item_id=1, name="A", source="shopee"), Product(item_id=2, name="B", source="shopee"),
                   Variant(model_id=99, item_id=1, name="lama", price=1, stock=5),
                   Promo(id="voucher-7", kind="voucher", name="Lama", detail="potongan Rp1")])
        s.commit()

    class Fake:
        async def get_item_list(self, offset=0):
            return {"item": [{"item_id": 1}], "has_next_page": False}

        async def get_item_base_info(self, ids):
            return {"item_list": [{"item_id": 1, "item_name": "A", "has_model": False,
                                   "price_info": [{"current_price": 10}], "stock_info_v2": {}}]}

        async def get_voucher_list(self):
            return {"voucher_list": []}

    asyncio.run(sync_from_shopee(sm, Fake()))
    with sm() as s:
        assert s.get(Product, 1).active and not s.get(Product, 2).active
        assert s.get(Variant, 99) is None and s.get(Promo, "voucher-7") is None
