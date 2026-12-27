"""Panggung: satu atau dua host yang bicara di studio, dirender saat itu juga tanpa GPU.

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


def pose(t: float, energy: float = 0) -> tuple[int, float, float, float, float]:
    """(kedip, dx, dy, condong, tinggi) pada waktu t. `energy` 0..1: keras suara saat ini; kepala ikut bergerak.

    Beberapa ayunan dengan irama berbeda dijumlahkan supaya geraknya tidak terasa berulang.
    """
    b = min(t % 4.3, t % 11.7)  # menutup, tertutup, lalu membuka: sekitar seperlima detik
    blink = 1 if b < .04 or .12 <= b < .20 else 2 if b < .12 else 0
    sway = math.sin(t * .47) * .5 + math.sin(t * .29 + 1) * .5
    lean = .016 * sway + energy * (.010 * math.sin(t * 2.3) + .006 * math.sin(t * 3.7 + 2))
    tall = 1 + .0022 * math.sin(t * 1.45) - energy * .007 * (.5 + .5 * math.sin(t * 4.1 + math.sin(t * .9)))
    return blink, 3 * math.sin(t * .23), 0., lean, tall


GESTURES = {"notice": 2.4, "nod": 1.3, "laugh": 1.9, "happy": 2.2}  # lama gerakan (detik)


def gesture(kind: str, t: float) -> tuple[float, float, float]:
    """(maju, condong, tinggi) tambahan pada detik ke-t sebuah reaksi. Mulai dan berakhir di nol, jadi tidak tersentak."""
    dur = GESTURES[kind]
    if not 0 < t < dur:
        return 0., 0., 0.
    x = max(0., min(1., t / .55, (dur - t) / .75))
    env = x * x * (3 - 2 * x)
    if kind == "notice":  # mendekat ke layar, membaca komentar
        return .085 * env, .014 * env, -.004 * env
    if kind == "nod":
        return .015 * env, 0., -.020 * env * math.sin(math.pi * t / .5) ** 2
    if kind == "laugh":  # badan berguncang kecil
        return .020 * env, .012 * env * math.sin(t * 5), .008 * env * math.sin(t * 19)
    return .050 * env, -.022 * env, .006 * env  # happy: maju sambil memiringkan badan


@dataclass
class _Speech:
    start: float
    duration: float
    track: list[int]
    who: str | None = None


class Stage:
    """Avatar bawaan. Antarmukanya sama dengan avatar lain: speak, interrupt, health."""

    def __init__(self, cast=(ch.DEFAULT,), studio: str = ch.DEFAULT_STUDIO, time_scale: float = 1.0):
        self.time_scale = time_scale
        self.cast, self.studio = tuple(cast), studio
        self.who: str | None = None  # host yang mengucapkan kalimat berikutnya
        self._say: _Speech | None = None
        self._moves: tuple[tuple[str, float], ...] = ()  # reaksi yang sedang berjalan: (jenis, mulai)
        self._pcm = np.zeros(0, np.int16)
        self._lock = threading.Lock()  # suara diambil thread compositor
        self.audio_wanted = False  # compositor menyalakan ini; tanpa pembaca, suara tidak ditimbun

    def set_cast(self, cast, studio: str) -> None:
        self.cast, self.studio = tuple(cast), studio

    def react(self, kind: str) -> None:
        """Badan bereaksi terhadap chat, sambil tetap bicara kalau sedang bicara."""
        now = time.monotonic()
        live = tuple(m for m in self._moves if now - m[1] < GESTURES[m[0]] + .3)
        if len(live) < 2 and kind not in (m[0] for m in live):  # chat ramai: tidak menumpuk gerakan
            self._moves = (*live, (kind, now))

    def warm(self, w: int, h: int) -> None:
        ch.warm(self.cast, w, h, self.studio)

    async def speak(self, clip: AudioClip) -> None:
        pcm = decode_wav(clip.wav)
        dur = clip.duration * self.time_scale
        real = len(pcm) / RATE > clip.duration * .5  # suara kosong (demo) lebih pendek dari durasinya
        say = _Speech(time.monotonic(), dur, mouth_track(pcm) if real else [], self.who)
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

    def energy(self, now: float) -> float:
        """Keras suara rata-rata di sekitar saat ini (0..1), dilembutkan supaya gerak kepala tidak tersentak."""
        s = self._say
        if s is None:
            return 0
        t = now - s.start
        edge = max(0., min(1., t / .4, (s.duration - t) / .4))
        if not s.track:
            return .6 * edge
        i = int(t / STEP)
        near = s.track[max(0, i - 8):i + 9]
        return edge * min(1., sum(near) / max(1, len(near)) / 2.5)

    def image(self, w: int, h: int, panel: np.ndarray | None = None) -> np.ndarray:
        now, cast, say, k = time.monotonic(), self.cast, self._say, w / ch.W
        moves = []
        for i, cid in enumerate(cast):
            talks = say is not None and (say.who == cid or say.who not in cast and i == 0)
            # dua host tidak berkedip dan bernapas bersamaan
            blink, dx, dy, lean, tall = pose(now + i * 5.3, self.energy(now) if talks else 0)
            if say is not None and not talks and len(cast) == 2:
                t = now - say.start
                near = max(0., min(1., t / .7, (say.duration - t) / .7))  # pelan-pelan, tidak melompat
                near = near * near * (3 - 2 * near)
                lean += (.012 if i == 0 else -.012) * near  # yang mendengarkan sedikit condong ke rekannya
            zoom = 1.
            for kind, t0 in self._moves:
                # berdua: yang kedua bereaksi sedikit lebih lambat, seperti orang sungguhan
                near, side, up = gesture(kind, now - t0 - i * .25)
                zoom, lean, tall = zoom + near, lean + side, tall + up
            moves.append((self.mouth(now) if talks else 0, blink, dx * k, dy * k, lean, tall, zoom))
        return ch.scene(cast, w, h, moves, self.studio, panel)

    def pcm(self, n: int) -> bytes:
        """n sampel berikutnya untuk encoder; diam kalau tidak ada yang diucapkan."""
        with self._lock:
            take, self._pcm = self._pcm[:n], self._pcm[n:]
        return take.tobytes() + bytes(2 * (n - len(take)))
