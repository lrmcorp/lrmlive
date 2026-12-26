"""Panggung karakter bawaan: avatar 2D yang bicara, dirender saat itu juga tanpa GPU.

Dipakai di tiga tempat dengan gambar yang sama:
  - live: compositor mengambil frame dan suara dari sini lalu mengirimnya ke Shopee,
  - mode siaga dan demo: dashboard mengambil frame untuk layar pratinjau.

Aturan 3: gerak mulut dihitung dari suara yang baru disintesis untuk ucapan itu; tidak ada rekaman yang diputar ulang.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import threading
import time
import wave
from dataclasses import dataclass

import numpy as np

from . import characters as ch
from .speech import AudioClip

log = logging.getLogger(__name__)

RATE = 22050  # laju suara ke encoder; sama dengan keluaran Piper
STEP = 0.04  # panjang satu langkah gerak mulut (detik)


def decode_wav(data: bytes) -> np.ndarray:
    """WAV PCM 16-bit menjadi mono int16 pada RATE."""
    with wave.open(io.BytesIO(data), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("WAV harus PCM 16-bit")
        rate, chans = w.getframerate(), w.getnchannels()
        pcm = np.frombuffer(w.readframes(w.getnframes()), np.int16)
    if chans > 1:
        pcm = pcm[: len(pcm) // chans * chans].reshape(-1, chans).mean(axis=1).astype(np.int16)
    if rate != RATE and len(pcm):
        n = int(len(pcm) * RATE / rate)
        pcm = np.interp(np.arange(n) * rate / RATE, np.arange(len(pcm)), pcm).astype(np.int16)
    return pcm


def mouth_track(pcm: np.ndarray) -> list[int]:
    """Bukaan mulut (0..4) tiap STEP detik, dari kerasnya suara."""
    n = int(RATE * STEP)
    if len(pcm) < n:
        return []
    x = pcm[: len(pcm) // n * n].reshape(-1, n).astype(np.float32)
    rms = np.sqrt((x * x).mean(axis=1))
    top = float(np.percentile(rms, 92))
    if top < 60:  # senyap
        return [0] * len(rms)
    return [int(v) for v in np.clip(np.round(rms / top * 3.6), 0, ch.MOUTHS - 1)]


def talk_pattern(t: float) -> int:
    """Gerak mulut perkiraan saat tidak ada suara sungguhan (demo dan contoh di pemilih karakter)."""
    v = math.sin(t * 17) * .55 + math.sin(t * 7.3 + 1) * .45
    return 0 if math.sin(t * 2.1) < -.93 else int(max(0, min(4, round(1.9 + v * 2.3))))


def pose(t: float) -> tuple[bool, int, int]:
    """Kedip dan gerak napas pada waktu t."""
    blink = (t % 4.3) < .14 or (t % 11.7) < .14
    return blink, round(2 * math.sin(t * .7)), 4 + round(3 * math.sin(t * 1.6))


@dataclass
class _Speech:
    start: float
    duration: float
    track: list[int]


class Stage:
    """Avatar bawaan. Antarmukanya sama dengan avatar lain: speak, interrupt, health."""

    def __init__(self, character: str = ch.DEFAULT, time_scale: float = 1.0):
        self.time_scale = time_scale
        self.character = ch.get_character(character)
        self._say: _Speech | None = None
        self._pcm = np.zeros(0, np.int16)
        self._lock = threading.Lock()  # suara diambil thread compositor
        self.audio_wanted = False  # compositor menyalakan ini; tanpa pembaca, suara tidak ditimbun

    def set_character(self, cid: str) -> None:
        self.character = ch.CHARACTERS[cid]

    def warm(self, w: int, h: int, cid: str | None = None) -> None:
        """Gambar semua keadaan mulut lebih dulu supaya frame pertama tidak tersendat."""
        for m in range(ch.MOUTHS):
            for b in (False, True):
                ch.render(cid or self.character.id, w, h, m, b)

    async def speak(self, clip: AudioClip) -> None:
        pcm = decode_wav(clip.wav)
        dur = clip.duration * self.time_scale
        real = len(pcm) / RATE > clip.duration * .5  # suara kosong (demo) lebih pendek dari durasinya
        say = _Speech(time.monotonic(), dur, mouth_track(pcm) if real else [])
        if self.audio_wanted and real:
            with self._lock:
                self._pcm = np.concatenate([self._pcm, pcm])
        self._say = say
        try:
            await asyncio.sleep(dur)
        except asyncio.CancelledError:
            self._hush()
            raise
        finally:
            if self._say is say:
                self._say = None

    def _hush(self) -> None:
        with self._lock:
            self._pcm = np.zeros(0, np.int16)

    async def interrupt(self) -> None:
        self._say = None
        self._hush()

    async def health(self) -> bool:
        return True

    @property
    def speaking(self) -> bool:
        return self._say is not None

    def mouth(self, now: float) -> int:
        s = self._say
        if s is None:
            return 0
        t = now - s.start
        if t >= s.duration:
            return 0
        if not s.track:
            return talk_pattern(t)
        i = int(t / STEP)
        return s.track[i] if i < len(s.track) else 0

    def image(self, w: int, h: int) -> np.ndarray:
        now = time.monotonic()
        blink, dx, dy = pose(now)
        k = w / ch.W
        return ch.render(self.character.id, w, h, self.mouth(now), blink, round(dx * k), round(dy * k))

    def pcm(self, n: int) -> bytes:
        """n sampel berikutnya untuk encoder; diam kalau tidak ada yang diucapkan."""
        with self._lock:
            take, self._pcm = self._pcm[:n], self._pcm[n:]
        return take.tobytes() + bytes(2 * (n - len(take)))
