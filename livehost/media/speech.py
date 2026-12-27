"""Suara (TTS) dan avatar.

Adapter bisa diganti tanpa mengubah otak:
  - TTS   : `ElevenLabsTTS` (suara alami per host, berbayar) | `PiperTTS` (open source, versi hemat) | `NullTTS` (demo/test)
  - Avatar: `Stage` (host di studio, tanpa GPU, lihat stage.py) | `LiveTalkingAvatar` (open source, GPU) | `NullAvatar` (demo/test)

Aturan 3: semua audio disintesis saat itu juga; tidak ada cache audio dan
tidak ada pemutaran rekaman.
"""

from __future__ import annotations

import asyncio
import io
import logging
import struct
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..textutil import speakable

log = logging.getLogger(__name__)

CHARS_PER_SEC = 14.0  # perkiraan kecepatan bicara bahasa Indonesia


@dataclass
class AudioClip:
    wav: bytes
    duration: float


def silent_wav(seconds: float, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack("<h", 0) * int(seconds * rate))
    return buf.getvalue()


def wav_duration(data: bytes) -> float:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def repitch(clip: AudioClip, factor: float) -> AudioClip:
    """Tinggi suara lain dari model yang sama: diputar sedikit lebih cepat atau lambat."""
    if abs(factor - 1) < .005:
        return clip
    with wave.open(io.BytesIO(clip.wav), "rb") as r:
        params, frames = r.getparams(), r.readframes(r.getnframes())
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams(params._replace(framerate=round(params.framerate * factor)))
        w.writeframes(frames)
    return AudioClip(buf.getvalue(), clip.duration / factor)


class NullTTS:
    async def synth(self, text: str) -> AudioClip:
        dur = max(0.6, len(text) / CHARS_PER_SEC)
        return AudioClip(silent_wav(min(dur, 0.05)), dur)


class PiperTTS:
    """Piper (MIT) lewat CLI. Model suara `.onnx` + `.onnx.json` dipasang terpisah.

    Cek lisensi suara di model card sebelum dipakai komersial (lihat docs/versi-hemat.md).
    """

    def __init__(self, binary: str, model: str):
        if not model:
            raise RuntimeError("PIPER_MODEL belum di-set")
        self.binary, self.model, self.default_model = binary, model, model

    def use_voice(self, model: str | None) -> None:
        """Ganti model suara; None berarti kembali ke suara bawaan."""
        self.model = model or self.default_model

    async def synth(self, text: str) -> AudioClip:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out.wav"
            proc = await asyncio.create_subprocess_exec(
                self.binary, "--model", self.model, "--output_file", str(out),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, err = await asyncio.wait_for(proc.communicate(text.encode("utf-8")), timeout=30)
            except BaseException:  # dipotong atau macet: jangan tinggalkan proses piper
                if proc.returncode is None:
                    proc.kill()
                raise
            if proc.returncode != 0:
                raise RuntimeError(f"piper gagal: {err.decode(errors='ignore')[:300]}")
            data = out.read_bytes()
        return AudioClip(data, wav_duration(data))


class ElevenLabsTTS:
    """Suara alami ElevenLabs, satu suara tetap per host (`voice` di host.json).

    Kalau layanan menolak atau tidak menjawab (kredit habis, jaringan putus), kalimat itu diucapkan `backup`
    supaya live tidak bisu; tanpa backup, kesalahannya diteruskan ke dashboard.
    """

    RATE = 22050

    def __init__(self, key: str, model: str, default_voice: str, backup=None, transport=None):
        if not key:
            raise RuntimeError("elevenlabs_api_key belum diisi")
        self.model, self.voice, self.default_voice, self.backup = model, default_voice, default_voice, backup
        self._http = httpx.AsyncClient(base_url="https://api.elevenlabs.io", headers={"xi-api-key": key},
                                       timeout=httpx.Timeout(15, connect=5), transport=transport)

    def host_voice(self, host) -> str:
        return getattr(host, "voice", "") or self.default_voice

    def use_voice(self, voice: str | None) -> None:
        self.voice = voice or self.default_voice

    async def synth(self, text: str) -> AudioClip:
        try:
            r = await self._http.post(
                f"/v1/text-to-speech/{self.voice}", params={"output_format": f"pcm_{self.RATE}"},
                json={"text": text, "model_id": self.model, "language_code": "id",
                      "voice_settings": {"stability": .45, "similarity_boost": .8, "style": 0, "use_speaker_boost": True}})
            if r.status_code != 200 or len(r.content) < 200:
                raise RuntimeError(f"ElevenLabs menolak (HTTP {r.status_code}): {r.text[:200] if r.status_code != 200 else 'suara kosong'}")
        except (httpx.HTTPError, RuntimeError) as e:
            if self.backup is None:
                raise RuntimeError(f"Suara ElevenLabs gagal: {str(e) or type(e).__name__}") from e
            log.warning("Suara cadangan dipakai: %s", str(e) or type(e).__name__)
            return await self.backup.synth(text)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.RATE)
            w.writeframes(r.content[:len(r.content) // 2 * 2])
        return AudioClip(buf.getvalue(), wav_duration(buf.getvalue()))

    async def aclose(self) -> None:
        await self._http.aclose()


class NullAvatar:
    """Tanpa video: hanya menunggu selama durasi audio (dipercepat oleh time_scale)."""

    def __init__(self, time_scale: float = 1.0):
        self.time_scale = time_scale

    async def speak(self, clip: AudioClip) -> None:
        await asyncio.sleep(clip.duration * self.time_scale)

    async def interrupt(self) -> None:
        return None

    async def health(self) -> bool:
        return True


class AvatarError(RuntimeError):
    pass


class LiveTalkingAvatar:
    """Host realistis: adapter LiveTalking (github.com/lipku/LiveTalking, Apache-2.0).

    LiveTalking menerima audio lewat HTTP dan mengeluarkan video avatar (RTMP) ke relay lokal; compositor kita
    membaca video itu. LiveTalking menjawab HTTP 200 juga saat gagal; yang menentukan adalah "code" di isinya.
    Daftar dan pergantian wajah dilayani deploy/livetalking/host_server.py (`control_url`).
    """

    def __init__(self, base_url: str, session_id: int = 0, control_url: str = "", transport=None):
        self.base = base_url.rstrip("/")
        self.control = control_url.rstrip("/")
        self.sid = str(session_id)  # LiveTalking menyimpan sesi dengan kunci teks
        self.http = httpx.AsyncClient(timeout=10.0, transport=transport)

    async def _post(self, path: str, **kw):
        r = await self.http.post(self.base + path, **kw)
        r.raise_for_status()
        d = r.json()
        if d.get("code") != 0:
            raise AvatarError(f"LiveTalking menolak {path}: {d.get('msg')}")
        return d.get("data")

    async def speak(self, clip: AudioClip) -> None:
        t0 = time.monotonic()
        await self._post("/humanaudio", data={"sessionid": self.sid}, files={"file": ("say.wav", clip.wav, "audio/wav")})
        # LiveTalking memutar audio secara asinkron; tunggu sampai selesai diucapkan.
        remaining = clip.duration - (time.monotonic() - t0)
        if remaining > 0:
            await asyncio.sleep(remaining)

    async def interrupt(self) -> None:
        try:
            await self._post("/interrupt_talk", json={"sessionid": self.sid})
        except (httpx.HTTPError, AvatarError, ValueError) as e:
            log.warning("Gagal interrupt avatar: %s", e)

    async def health(self) -> bool:
        """Sesi avatar sudah terbentuk (wajah dan model selesai dimuat), bukan sekadar server menyala."""
        try:
            await self._post("/is_speaking", json={"sessionid": self.sid}, timeout=3.0)
            return True
        except (httpx.HTTPError, AvatarError, ValueError):
            return False

    async def hosts(self) -> dict:
        """{"active": id, "hosts": [{id, name, gender, origin, look}]}"""
        try:
            r = await self.http.get(self.control + "/hosts", timeout=4.0)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
            raise AvatarError("Mesin GPU (LiveTalking) belum bisa dihubungi.") from e

    async def photo(self, cid: str) -> bytes | None:
        try:
            r = await self.http.get(f"{self.control}/hosts/{cid}.jpg", timeout=4.0)
        except (httpx.HTTPError, httpx.InvalidURL):
            return None
        return r.content if r.status_code == 200 else None

    async def select(self, cid: str) -> None:
        try:
            r = await self.http.post(self.control + "/active", json={"id": cid}, timeout=20.0)
            r.raise_for_status()
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise AvatarError("LiveTalking gagal mengganti host.") from e


class Speaker:
    """Gabungan TTS + avatar. Satu ucapan pada satu waktu."""

    def __init__(self, tts, avatar):
        self.tts, self.avatar = tts, avatar
        self._lock = asyncio.Lock()
        self._tts_lock = asyncio.Lock()  # suara TTS dipilih per host, jadi dua pembuatan suara tidak boleh bersamaan
        self._ready: dict[tuple[str, str | None], object] = {}  # suara kalimat berikutnya yang sudah jadi
        self.on_start = None  # dipanggil begitu sebuah kalimat mulai terdengar
        self.last_tts_ms = 0
        self.voices: dict[str, tuple[str | None, float]] = {}  # host -> (file suara, tinggi suara)

    async def say(self, text: str, who: str | None = None) -> float:
        async with self._lock:
            clip = await self._clip(text, who)
            if hasattr(self.avatar, "who"):
                self.avatar.who = who
            if self.on_start:
                self.on_start()
            await self.avatar.speak(clip)
            return clip.duration

    async def _clip(self, text: str, who: str | None, keep: bool = False):
        async with self._tts_lock:
            voice, pitch = self.voices.get(who, (None, 1.0))
            key = (text, voice)
            if key in self._ready:
                return self._ready[key] if keep else self._ready.pop(key)
            if hasattr(self.tts, "use_voice"):
                self.tts.use_voice(voice)
            t0 = time.monotonic()
            clip = repitch(await self.tts.synth(speakable(text)), pitch)
            self.last_tts_ms = int((time.monotonic() - t0) * 1000)
            if keep:
                self._ready[key] = clip
                while len(self._ready) > 4:
                    self._ready.pop(next(iter(self._ready)))
            return clip

    async def prepare(self, text: str, who: str | None = None) -> None:
        """Buat suara kalimat berikutnya selagi yang sekarang terdengar, supaya tidak ada jeda di antaranya."""
        await self._clip(text, who, keep=True)

    async def interrupt(self) -> None:
        await self.avatar.interrupt()
