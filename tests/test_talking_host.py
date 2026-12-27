import importlib.util
from pathlib import Path

import numpy as np
import pytest

spec = importlib.util.spec_from_file_location("talking", Path(__file__).parents[1] / "tools/make_talking_host.py")
talking = importlib.util.module_from_spec(spec)
spec.loader.exec_module(talking)


def test_mouth_closes_in_pauses_and_opens_while_speaking():
    rng = np.random.default_rng(1)
    audio = np.concatenate([np.zeros(16000), rng.normal(0, .2, 16000), np.zeros(16000)])
    level = talking.speech_level(audio, 75)
    assert len(level) == 75
    assert level[:20].max() < .05 and level[55:].max() < .05
    assert level[30:45].min() > .95


def test_silent_audio_does_not_break():
    assert np.isfinite(talking.speech_level(np.zeros(100), 10)).all()


@pytest.mark.parametrize("trait", talking.SIFAT)
def test_eyes_move_and_blink_like_a_person(trait):
    t = talking.SIFAT[trait]
    assert t["emotion"] in talking.EMOSI
    look, lids = talking.eye_track(1000, t["blink"])
    assert len(look) == len(lids) == 1000 and np.isfinite(look).all()
    assert (np.abs(np.diff(look[:, 0])).reshape(-1, 27).max(1) > 0).all()  # tidak pernah menatap beku
    assert np.abs(look).max() < 20 and (look[:, 1] < -4).any()  # sesekali melirik chat
    closed = lids > .5
    starts = np.flatnonzero(np.diff(closed.astype(int)) == 1)
    assert 5 <= len(starts) <= 30  # 8 sampai 45 kedipan per menit
    assert closed.sum() / len(starts) <= 5  # tertutup paling lama 0,2 detik


def test_short_clip_does_not_break_the_eyes():
    look, lids = talking.eye_track(3, (45, 105))
    assert look.shape == (3, 2) and not lids.any()
