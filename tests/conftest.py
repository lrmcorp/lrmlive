import pytest

from livehost.config import Settings
from livehost.db import make_sessionmaker
from livehost.kb.store import KnowledgeBase
from livehost.kb.sync import seed_demo_kb


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ALLOW_MAIN_SHOP", raising=False)
    monkeypatch.delenv("SHOPEE_AI_LIVE_APPROVAL_REF", raising=False)
    s = Settings()
    s.time_scale = 0.02
    s.shopee_shop_id = 1
    return s


@pytest.fixture
def sm(tmp_path):
    sm = make_sessionmaker(f"sqlite:///{tmp_path}/t.db")
    seed_demo_kb(sm)
    return sm


@pytest.fixture
def kb(sm):
    return KnowledgeBase(sm, 900)
