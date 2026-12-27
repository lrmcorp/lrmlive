"""Tiap host menjawab dengan caranya sendiri, dan kebiasaan manusia dipelajari hanya dari data toko sendiri."""
import asyncio
import re

from sqlalchemy import select

from livehost.brain import manners
from livehost.brain.llm import FakeLLM
from livehost.brain.triage import triage
from livehost.db import LiveSession, Utterance
from livehost.main import build
from livehost.media.characters import CHARACTERS, persona
from livehost.media.speech import NullTTS
from livehost.media.stage import Stage
from livehost.show.orchestrator import CastPlan
from livehost.tiktok.live import TikTokLive


def test_every_host_answers_and_explains_differently():
    hosts = list(CHARACTERS.values())
    for field in ("answering", "explaining", "checking"):
        assert len({getattr(h, field) for h in hosts}) == len(hosts), field
    lines = [x for h in hosts for group in h.reactions.values() for x in group]
    assert len(set(lines)) == len(lines)
    for h in hosts:
        assert set(h.reactions) == {"laugh", "love", "thanks", "buy"}, h.id
        assert all(len(v) >= 2 for v in h.reactions.values()), h.id  # supaya tidak mengulang kalimat yang sama
        prompt = persona([h])
        assert h.answering in prompt and h.explaining in prompt


def test_fixed_lines_name_the_viewer_and_claim_nothing():
    for h in CHARACTERS.values():
        for line in [h.checking, *(x for g in h.reactions.values() for x in g)]:
            said = line.format(n="Rina")
            assert "Rina" in said and "{" not in said
            assert not re.search(r"\d|gratis|diskon|promo|garansi|stok", said, re.I), said
            assert triage(said).category not in ("spam", "abuse"), said
        assert "admin" in h.checking


def _say(sm, texts, kind="manual"):
    with sm() as s:
        live = LiveSession(shop_id=1)
        s.add(live)
        s.flush()
        s.add_all(Utterance(session_id=live.id, kind=kind, text=t) for t in texts)
        s.commit()


def test_learns_habits_without_copying_sentences(sm, tmp_path):
    _say(sm, [f"Kak Rahasia{i}, ini Rp59.000 ya, mau warna apa?" for i in range(30)])
    out = manners.learn(sm, tmp_path)
    assert "30 ucapan" in out and "ya" in out and "100%" in out
    assert "Rahasia" not in out and "59" not in out


def test_too_few_or_ai_lines_are_not_learned(sm, tmp_path):
    _say(sm, ["Halo Kak, apa kabar?"] * 5)
    _say(sm, ["Ini jawaban AI ya Kak."] * 50, kind="reply")
    assert manners.learn(sm, tmp_path) == manners.BASELINE


def test_learns_from_own_transcripts(sm, tmp_path):
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "live1.txt").write_text("Nah ini dia kak. " * 25, encoding="utf-8")
    assert "25 ucapan" in manners.learn(sm, tmp_path)


def test_live_uses_the_hosts_own_lines_and_learned_habits(settings, sm):
    settings.reaction_min_gap_sec = 0
    (settings.data_dir / "transcripts").mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "transcripts" / "a.txt").write_text("Nah ini dia kak. " * 25, encoding="utf-8")

    async def go():
        live = TikTokLive(0)
        orch, _ = build(settings, sm, live, FakeLLM(seed=1), NullTTS(), Stage(time_scale=settings.time_scale))
        orch.set_cast(CastPlan(auto=False, size=1, ids=["laras"]))
        await orch.start("Latihan", cover_image_url="-")
        for name, text in (("tono", "wkwkwk"), ("joko", "bisa buat nyembuhin asam urat?")):
            live.inject(name, text)
            await asyncio.sleep(1.5)
        prompts = orch.replies.system, orch.script.system
        await orch.emergency_stop("selesai")
        return prompts

    prompts = asyncio.run(go())
    assert all("25 ucapan" in p and p.index("ATURAN WAJIB") < p.index("CARA MANUSIA") for p in prompts)
    with sm() as s:
        said = list(s.scalars(select(Utterance)))
    laras = CHARACTERS["laras"]
    assert any(u.kind == "react" and u.text in [x.format(n="tono") for x in laras.reactions["laugh"]] for u in said)
    assert any(u.kind == "escalate" and u.text.endswith(" " + laras.checking.format(n="joko")) for u in said)
