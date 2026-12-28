"""Suara -> bentuk bibir, tanpa GPU: membuka di a, mengerucut di o dan u, melebar di i dan e, menutup di m, b, dan p.

`lips.npz` adalah jaringan kecil (satu lapis tersembunyi) yang dilatih dari ucapan bahasa Indonesia buatan mesin suara, dengan
waktu tiap hurufnya. Ia membaca warna suara, jadi bekerja untuk mesin suara apa pun dan kalimat apa pun.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np

RATE = 22050
HOP = RATE // 50  # satu tebakan tiap 20 milidetik
FPS = 25
CONTEXT = 5
LEAD = 0  # gambar bibir mendahului suara; 0 paling pas menurut pengukuran sinkron
GAIN = 1.3
SHUT = .7  # tebakan di bawah ini dianggap bibir rapat


@lru_cache(maxsize=1)
def _net() -> dict[str, np.ndarray]:
    with np.load(Path(__file__).with_name("lips.npz")) as z:
        return {k: z[k].astype(np.float32) for k in z.files}


def loudness(pcm: np.ndarray) -> np.ndarray:
    """Keras suara 0..1 tiap gambar, dibanding bagian paling kerasnya."""
    n = RATE // FPS
    x = pcm[: len(pcm) // n * n].reshape(-1, n).astype(np.float32)
    if not len(x):
        return np.zeros(0, np.float32)
    rms = np.sqrt((x * x).mean(1))
    top = float(np.percentile(rms, 92))
    return np.zeros(len(x), np.float32) if top < 60 else np.clip(rms / top, 0, 1.2) / 1.2


def track(pcm: np.ndarray) -> np.ndarray:
    """(bukaan persen tinggi wajah, bentuk -1..1) untuk tiap gambar, 25 per detik. `pcm`: mono int16 pada RATE."""
    loud, n = loudness(pcm), _net()
    frames = len(loud)
    if not loud.any():
        return np.zeros((frames, 2), np.float32)
    y = pcm.astype(np.float32) / 32768
    y *= .5 / max(np.abs(y).max(), 1e-3)
    half = frames * 2
    z = np.pad(y, (512 - HOP // 2, 1024 + HOP))
    spec = np.stack([z[i * HOP:i * HOP + 1024] for i in range(half)]) * np.hanning(1024).astype(np.float32)
    e = np.log(np.abs(np.fft.rfft(spec, axis=1)) ** 2 @ n["mel"].T + 1e-6)
    e = np.clip((e - np.percentile(e.max(1), 95)) / 4 + 2, -2, 2.5)
    pad = np.pad(e, ((CONTEXT, CONTEXT), (0, 0)), mode="edge")
    x = (np.hstack([pad[k:k + half] for k in range(2 * CONTEXT + 1)]) - n["mu"]) / n["sd"]
    out = np.tanh(x @ n["w1"].T + n["b1"]) @ n["w2"].T + n["b2"]
    # Dua tebakan jadi satu gambar. Bibir rapat (m, b, p) sangat singkat, jadi ambil yang paling tertutup kalau salah satunya rapat.
    pair = out.reshape(-1, 2, 2)
    q = pair.mean(1)
    q[:, 0] = np.where(pair[..., 0].min(1) < SHUT, pair[..., 0].min(1), q[:, 0])
    voiced = np.clip((loud - .035) / .08, 0, 1)
    q[:, 0] = np.clip(q[:, 0] * GAIN, 0, 6.4) * voiced
    q[:, 1] = np.clip(q[:, 1] * 1.25, -1, 1) * voiced
    return np.pad(q[LEAD:], ((0, min(LEAD, frames)), (0, 0))).astype(np.float32)


def accents(loud: np.ndarray) -> list[tuple[float, float]]:
    """(detik, kuat 0..1) suku kata yang ditekan: di situlah orang mengangguk dan menggerakkan tangan."""
    if len(loud) < 5:
        return []
    s = np.convolve(np.pad(loud, 2, mode="edge"), (.1, .2, .4, .2, .1), "valid")
    floor = np.array([s[max(0, i - 9):i + 10].mean() for i in range(len(s))])
    out: list[tuple[float, float]] = []
    for i in range(1, len(s) - 1):
        if s[i] >= s[i - 1] and s[i] > s[i + 1] and s[i] > floor[i] * 1.12 and s[i] > .25:
            hit = (i / FPS, float(np.clip((s[i] - floor[i]) * 2.6, .15, 1)))
            if out and hit[0] - out[-1][0] < .30:
                out[-1] = max(out[-1], hit, key=lambda v: v[1])
            else:
                out.append(hit)
    return out


def babble(seconds: float, seed: int = 0) -> np.ndarray:
    """Gerak bibir contoh saat belum ada suara (pemilih host dan demo)."""
    rng, n = np.random.default_rng(seed), max(1, int(seconds * FPS))
    q, i = np.zeros((n, 2), np.float32), 1
    while i < n - 3:
        if rng.random() < .10:
            i += int(rng.integers(5, 11))
            continue
        size, up, wide = int(rng.integers(4, 7)), rng.uniform(2, 5.8), rng.uniform(-.9, .9)
        bell = np.sin(np.linspace(0, np.pi, size + 1))[:n - i]
        q[i:i + len(bell), 0] = np.maximum(q[i:i + len(bell), 0], up * bell)
        q[i:i + len(bell), 1] = wide * bell
        i += size
    return q
