"""Aturan 2: label AI selalu ada di frame dan tidak bisa dimatikan dari pengaturan."""

import dataclasses

import numpy as np

from livehost.config import Settings
from livehost.media.compositor import AI_LABEL_MARGIN, compose_frame, label_rgba


def _label_region(frame):
    lab = label_rgba(frame.shape[1])
    y, x = AI_LABEL_MARGIN + 3, AI_LABEL_MARGIN + lab.shape[1] - 6
    return frame[y, x]


def test_label_on_plain_frame():
    out = compose_frame(np.zeros((1280, 720, 3), np.uint8))
    r, g, b = _label_region(out)
    assert r > 150 and g < 80 and b < 100  # merah label


def test_label_on_clip_and_banner():
    avatar = np.full((1280, 720, 3), 255, np.uint8)
    clip = np.full((1280, 720, 3), 40, np.uint8)
    out = compose_frame(avatar, clip, banner="Voucher LIVEMALAM")
    r, g, b = _label_region(out)
    assert r > 150 and g < 80
    # avatar tetap tampil (picture-in-picture kanan bawah) saat klip diputar
    assert out[1280 - 100, 720 - 100].tolist() == [255, 255, 255]


def test_label_not_configurable():
    names = {f.name for f in dataclasses.fields(Settings)}
    assert not any("label" in n for n in names)
