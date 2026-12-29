"""Panggung: satu atau dua host yang bicara di studio, dirender saat itu juga tanpa GPU.

Dipakai di tiga tempat dengan gambar yang sama:
  - live: compositor mengambil frame dan suara dari sini lalu mengirimnya ke Shopee,
  - mode siaga dan demo: dashboard mengambil frame untuk layar pratinjau.

Aturan 3: gerak mulut dan badan dihitung dari suara yang baru disintesis untuk ucapan itu; tidak ada rekaman yang diputar ulang.
"""

from __future__ import annotations

import asyncio
import io
import logging
import threading
import time
import wave

import numpy as np

from . import characters as ch
from . import lips
from .acting import GESTURES, Actor, Line
from .lips import RATE
from .speech import AudioClip

log = logging.getLogger(__name__)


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


class Stage:
    """Avatar bawaan. Antarmukanya sama dengan avatar lain: speak, interrupt, health."""

    def __init__(self, cast=(ch.DEFAULT,), studio: str = ch.DEFAULT_STUDIO, time_scale: float = 1.0):
        self.time_scale = time_scale
        self.cast, self.studio = tuple(cast), studio
        self.who: str | None = None  # host yang mengucapkan kalimat berikutnya
        self._say: Line | None = None
        self._moves: tuple[tuple[str, float], ...] = ()  # reaksi yang sedang berjalan: (jenis, mulai)
        self._pcm = np.zeros(0, np.int16)
        self._lock = threading.Lock()  # suara diambil thread compositor
        self._actors: dict[str, Actor] = {}
        self._body = threading.Lock()  # gambar bisa diminta siaran dan dashboard bersamaan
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
        say = await asyncio.to_thread(self._line, pcm if real else None, dur, self.who)
        say.start = time.monotonic()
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

    @staticmethod
    def _line(pcm: np.ndarray | None, dur: float, who: str | None, seed: int = 0) -> Line:
        if pcm is None:
            mouth = lips.babble(dur, seed)
            return Line(0, dur, mouth, lips.accents(np.convolve(mouth[:, 0] / 6, np.ones(5) / 5, "same")), who)
        return Line(0, dur, lips.track(pcm), lips.accents(lips.loudness(pcm)), who)

    def rehearse(self) -> None:
        """Contoh sebelum host dipakai: tiap host bicara bergantian tanpa suara."""
        now, say = time.monotonic(), self._say
        if say is None or now > say.start + say.duration + .7:
            who = self.cast[(self.cast.index(say.who) + 1) % len(self.cast)] if say and say.who in self.cast else self.cast[0]
            line = self._line(None, 3.2, who, int(now) % 97)
            line.start = now + .1
            self._say = line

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

    def poses(self, now: float) -> list[ch.Pose]:
        """Keadaan sendi setiap host saat ini."""
        cast, say, out = self.cast, self._say, []
        with self._body:
            for i, cid in enumerate(cast):
                actor = self._actors.get(cid)
                if actor is None:
                    actor = self._actors[cid] = Actor(ch.CHARACTERS[cid].motion, seed=sum(map(ord, cid)))
                talks = say is not None and (say.who == cid or say.who not in cast and i == 0)
                partner = 0 if len(cast) < 2 or say is None or talks else (1 if i == 0 else -1)
                # berdua: yang kedua bereaksi sedikit lebih lambat, seperti orang sungguhan
                moves = [(kind, t0 + i * .25) for kind, t0 in self._moves]
                out.append(actor.pose(now, say if talks else None, partner, moves))
            for gone in set(self._actors) - set(cast):
                del self._actors[gone]
        return out

    def image(self, w: int, h: int, panel: np.ndarray | None = None) -> np.ndarray:
        cast = self.cast
        return ch.scene(cast, w, h, self.poses(time.monotonic())[:len(cast)], self.studio, panel)

    def pcm(self, n: int) -> bytes:
        """n sampel berikutnya untuk encoder; diam kalau tidak ada yang diucapkan."""
        with self._lock:
            take, self._pcm = self._pcm[:n], self._pcm[n:]
        return take.tobytes() + bytes(2 * (n - len(take)))
