import hashlib
import hmac

from cryptography.fernet import Fernet

from livehost.shopee.client import ShopTokens, TokenStore, push_address, sign


def test_sign_base_string_order():
    expected = hmac.new(b"key", b"2001/api/v2/livestream/get_latest_comment_list1700000000tok123", hashlib.sha256).hexdigest()
    assert sign("key", 2001, "/api/v2/livestream/get_latest_comment_list", 1700000000, "tok", 123) == expected


def test_push_address():
    assert push_address({"push_url": "rtmp://a/live", "push_key": "k1"}) == "rtmp://a/live/k1"
    assert push_address({"push_url": "rtmp://a/live/k1", "push_key": "k1"}) == "rtmp://a/live/k1"


def test_token_store_encrypted(tmp_path):
    store = TokenStore(tmp_path / "t.enc", Fernet.generate_key().decode())
    store.save(ShopTokens("ACCESS-SECRET", "REFRESH-SECRET", 1.0))
    raw = (tmp_path / "t.enc").read_bytes()
    assert b"ACCESS-SECRET" not in raw and b"REFRESH-SECRET" not in raw
    assert store.load().access_token == "ACCESS-SECRET"


def test_token_store_requires_key(tmp_path):
    import pytest

    with pytest.raises(RuntimeError):
        TokenStore(tmp_path / "t.enc", None)
