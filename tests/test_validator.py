from livehost.brain.validator import validate


def test_price_from_kb_ok(kb):
    pack = kb.facts_for_product(1001)
    assert validate("Kak Rina, varian Hitam M harganya Rp59.000 ya", pack).ok


def test_invented_price_rejected(kb):
    pack = kb.facts_for_product(1001)
    r = validate("Kak Rina, harganya cuma Rp49.000", pack)
    assert not r.ok and "49000" in r.reasons[0]


def test_invented_percent_rejected(kb):
    pack = kb.facts_for_product(1001)
    assert not validate("Lagi diskon 50% loh", pack).ok


def test_promo_without_fact_rejected(kb):
    pack = kb.facts_for_comment("bahannya apa", 1002)
    pack.facts = [f for f in pack.facts if not f.id.startswith("promo:")]
    assert not validate("Ada cashback buat kakak", pack).ok


def test_health_claim_rejected(kb):
    pack = kb.facts_for_product(1001)
    assert not validate("Kaos ini bisa menyembuhkan asam urat", pack).ok
    assert not validate("Dijamin original kak", pack).ok


def test_stock_needs_stock_fact(kb):
    pack = kb.facts_for_comment("retur gimana", None)
    assert not any(f.id.startswith("stock:") for f in pack.facts)
    assert not validate("Masih ready kak", pack).ok


def test_number_from_comment_allowed(kb):
    pack = kb.facts_for_product(1002)
    assert validate("Kak Andi, ukuran 28 sampai 34 ya", pack, comment="ukuran 28 ada?").ok
