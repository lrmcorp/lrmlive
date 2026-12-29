"""Shopee dan TikTok live bersamaan dalam satu proses: tidak boleh saling mencampuri."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from livehost.brain.llm import FakeLLM
from livehost.dashboard.app import Ctx, create_app, hash_password
from livehost.db import AuditLog, Comment, HostShop, LiveSession, Utterance
from livehost.main import build, start_lives
from livehost.media.characters import CHARACTERS
from livehost.media.speech import NullTTS
from livehost.media.stage import Stage
from livehost.shopee.mock import MockLive
from livehost.show.orchestrator import CastPlan, RuleViolation, claim_hosts, pair, remember_cast
from livehost.tiktok.live import TikTokLive


def two(settings, sm, tiktok_shop=0):
    lives = [build(settings, sm, live, FakeLLM(seed=1), NullTTS(), Stage(time_scale=settings.time_scale))[0]
             for live in (MockLive(comment_rate_per_min=.001, time_scale=settings.time_scale), TikTokLive(tiktok_shop))]
    pair(lives)
    return lives


def dashboard(settings, sm, lives, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("rahasia-panjang"))
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("SESSION_SECRET", "k")
    c = TestClient(create_app(Ctx(settings, sm, lives[0].bus, lives[0], lives=lives)))
    assert c.post("/api/login", json={"password": "rahasia-panjang"}).status_code == 200
    return c


def test_both_run_answer_and_stop_separately(settings, sm):
    async def go():
        a, b = two(settings, sm, 7495)
        await start_lives([a, b], "Live Malam")
        assert a.running and b.running and not set(a.cast) & set(b.cast)
        b.live.inject("rina", "kak harganya berapa?")
        await asyncio.sleep(1.5)
        await a.emergency_stop("tombol")
        said = b._turn
        await asyncio.sleep(1)
        assert not a.running and b.running and b._turn > said  # TikTok terus bicara setelah Shopee dihentikan
        await b.emergency_stop("tombol")
        return a, b

    a, b = asyncio.run(go())
    with sm() as s:
        shops = {x.id: x.shop_id for x in s.scalars(select(LiveSession))}
        assert shops == {a.session_id: 1, b.session_id: 7495}
        c = s.scalars(select(Comment).where(Comment.username == "rina")).one()
        assert c.session_id == b.session_id and c.status == "answered"
        assert {u.session_id for u in s.scalars(select(Utterance))} == set(shops)
        assert not any("shopee" in u.text.lower() for u in s.scalars(select(Utterance).where(Utterance.session_id == b.session_id)))


def test_one_failing_start_does_not_stop_the_other(settings, sm):
    async def go():
        a, b = two(settings, sm)

        async def refuse(*x, **k):
            raise RuntimeError("Shopee menolak")

        a.live.create_session = refuse
        await start_lives([a, b], "Live")
        assert not a.running and "Shopee menolak" in a.stop_reason and b.running
        b.live.create_session = refuse
        await b.emergency_stop("selesai")
        c, d = two(settings, sm)
        c.live.create_session = d.live.create_session = refuse
        with pytest.raises(SystemExit):
            await start_lives([c, d], "Live")

    asyncio.run(go())


def test_auto_rotation_leaves_hosts_for_the_other_shop(settings, sm):
    seen = set()
    for _ in range(20):  # 20 live Shopee, bergantian otomatis
        ids = CastPlan(size=2).pick(sm, 1)
        claim_hosts(sm, ids, 1)
        remember_cast(sm, ids)
        seen |= set(ids)
    assert len(seen) == 2 and len(CastPlan(size=2).pick(sm, 7495)) == 2
    with sm() as s:
        assert len(list(s.scalars(select(HostShop)))) == 2


def test_same_host_is_refused_or_gives_way(settings, sm):
    a, b = two(settings, sm)
    assert set(a.cast) != set(b.cast)
    a.set_cast(CastPlan(False, 1, [b.cast[0]]))  # TikTok memilih otomatis dan belum live: mengalah
    assert not set(a.cast) & set(b.cast)
    with pytest.raises(RuleViolation):
        b.set_cast(CastPlan(False, 1, list(a.cast)))
    # Pilihan tiap platform diingat sendiri-sendiri.
    b.set_cast(CastPlan(False, 1, ["aisyah"]))
    b.set_chat_reply(False)
    a2, b2 = two(settings, sm)
    assert (a2.cast, b2.cast) == (a.cast, ["aisyah"]) and a2.chat_reply and not b2.chat_reply
    assert set(a.cast) | {"aisyah"} <= set(CHARACTERS)


def test_dashboard_controls_only_the_named_live(settings, sm, monkeypatch):
    a, b = two(settings, sm)
    c = dashboard(settings, sm, [a, b], monkeypatch)
    a.running = b.running = True
    a.session_id, b.session_id = 1, 2
    assert [x["id"] for x in c.get("/api/state").json()["lives"]] == ["shopee", "tiktok"]
    assert c.get("/api/state").json()["platform"] == "shopee" and c.get("/api/state?live=tiktok").json()["platform"] == "tiktok"
    assert c.post("/api/say?live=tiktok", json={"text": "halo tiktok"}).status_code == 200
    assert (a.queue.qsize(), b.queue.qsize()) == (0, 1)
    assert c.post("/api/pause?live=tiktok").status_code == 200 and (a.paused, b.paused) == (False, True)
    assert c.post("/api/chat?live=tiktok", json={"text": "x"}).status_code == 200 and len(b.live._buffer) == 1
    assert c.get("/api/preview.jpg?live=tiktok").content != c.get("/api/preview.jpg").content
    # Nama yang salah tidak boleh jatuh ke live lain.
    assert c.post("/api/pause?live=lazada").status_code == 404 and not a.paused
    assert c.post("/api/emergency-stop?live=tiktok", json={}).status_code == 200
    assert a.running and not b.running
    with sm() as s:
        acts = {x.action for x in s.scalars(select(AuditLog))}
    assert {"jeda live (TikTok)", "stop darurat (TikTok)"} <= acts
    a.running = False


def test_event_stream_follows_the_named_live(settings, sm, monkeypatch):
    a, b = two(settings, sm)
    c = dashboard(settings, sm, [a, b], monkeypatch)
    with c.websocket_connect("/ws?live=tiktok") as w:
        a.bus.publish({"type": "focus", "name": "shopee"})
        b.bus.publish({"type": "focus", "name": "tiktok"})
        assert w.receive_json()["name"] == "tiktok"
