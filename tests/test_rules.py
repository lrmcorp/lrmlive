import pytest

from livehost.config import Settings
from livehost.show.orchestrator import RuleViolation, ensure_avatar_binding, spoken_name


def test_avatar_bound_to_one_shop(sm):
    ensure_avatar_binding(sm, "ava-1", 111)
    ensure_avatar_binding(sm, "ava-1", 111)  # idempoten
    with pytest.raises(RuleViolation):
        ensure_avatar_binding(sm, "ava-1", 222)
    with pytest.raises(RuleViolation):
        ensure_avatar_binding(sm, "ava-2", 111)


def test_test_session_by_default(monkeypatch):
    monkeypatch.delenv("ALLOW_MAIN_SHOP", raising=False)
    monkeypatch.delenv("SHOPEE_AI_LIVE_APPROVAL_REF", raising=False)
    assert Settings().is_test_live
    monkeypatch.setenv("ALLOW_MAIN_SHOP", "true")
    assert Settings().is_test_live  # belum ada nomor izin
    monkeypatch.setenv("SHOPEE_AI_LIVE_APPROVAL_REF", "SHP-123")
    assert not Settings().is_test_live


def test_spoken_name():
    assert spoken_name("rina_21") == "rina"
    assert spoken_name("budi.s") == "budi s"
    assert spoken_name("1234") == "kak"  # nama yang isinya angka tidak dibacakan
    assert spoken_name("diskon90persen") == "kak" and spoken_name("harga_semua_5rb") == "semua"
