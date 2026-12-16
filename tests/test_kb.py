from datetime import timedelta

from livehost.db import Variant, utcnow


def test_stale_price_not_given(sm, kb):
    with sm() as s:
        v = s.get(Variant, 10011)
        v.updated_at = utcnow() - timedelta(minutes=20)
        s.commit()
    ids = [f.id for f in kb.facts_for_product(1001).facts]
    assert "price:10011" not in ids and "stale:10011" in ids
    assert "price:10012" in ids


def test_match_by_alias(kb):
    pack = kb.facts_for_comment("chino nya ada ukuran 32?", None)
    assert pack.item_ids == [1002]


def test_policy_by_keyword(kb):
    ids = [f.id for f in kb.facts_for_comment("bisa retur?", 1001).facts]
    assert "policy:retur" in ids and "policy:cod" not in ids
