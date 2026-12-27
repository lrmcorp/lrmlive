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
def test_every_trait_blinks_within_the_clip(trait):
    t = talking.SIFAT[trait]
    assert t["emotion"] in talking.EMOSI
    found = talking.blinks(500, 15, t["blink"])
    assert found and max(found) < 500 and set(found.values()) == set(range(15))
