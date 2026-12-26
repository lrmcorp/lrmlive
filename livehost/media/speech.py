"""Suara (TTS) dan avatar.

Adapter bisa diganti tanpa mengubah otak:
  - TTS   : `PiperTTS` (open source, versi hemat) | `NullTTS` (demo/test)
  - Avatar: `Stage` (karakter bawaan 2D, tanpa GPU, lihat stage.py) | `LiveTalkingAvatar` (open source, GPU) | `NullAvatar` (demo/test)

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


class LiveTalkingAvatar:
    """Adapter LiveTalking (github.com/lipku/LiveTalking, Apache-2.0).

    LiveTalking menerima audio lewat HTTP dan mengeluarkan video avatar (RTMP/WebRTC)
    ke relay lokal; compositor kita membaca video itu. Endpoint yang dipakai:
      POST /humanaudio  (multipart: file, sessionid)  -> putar audio dengan lip-sync
      POST /human       (json: {sessionid, type:"echo", text:"", interrupt:true}) -> potong bicara
    Cocokkan endpoint dengan versi LiveTalking yang dipasang (uji Tahap 1).
    """

    def __init__(self, base_url: str, session_id: int = 0):
        self.base = base_url.rstrip("/")
        self.sid = session_id
        self.http = httpx.AsyncClient(timeout=10.0)

    async def speak(self, clip: AudioClip) -> None:
        t0 = time.monotonic()
        files = {"file": ("say.wav", clip.wav, "audio/wav")}
        r = await self.http.post(f"{self.base}/humanaudio", data={"sessionid": str(self.sid)}, files=files)
        r.raise_for_status()
        # LiveTalking memutar audio secara asinkron; tunggu sampai selesai diucapkan.
        remaining = clip.duration - (time.monotonic() - t0)
        if remaining > 0:
            await asyncio.sleep(remaining)

    async def interrupt(self) -> None:
        try:
            await self.http.post(f"{self.base}/human",
                                 json={"sessionid": self.sid, "type": "echo", "text": "", "interrupt": True})
        except httpx.HTTPError as e:
            log.warning("Gagal interrupt avatar: %s", e)

    async def health(self) -> bool:
        try:
            r = await self.http.get(self.base + "/", timeout=3.0)
            return r.status_code < 500
        except httpx.HTTPError:
            return False


class Speaker:
    """Gabungan TTS + avatar. Satu ucapan pada satu waktu."""

    def __init__(self, tts, avatar):
        self.tts, self.avatar = tts, avatar
        self._lock = asyncio.Lock()
        self.last_tts_ms = 0

    async def say(self, text: str) -> float:
        async with self._lock:
            t0 = time.monotonic()
            clip = await self.tts.synth(speakable(text))
            self.last_tts_ms = int((time.monotonic() - t0) * 1000)
            await self.avatar.speak(clip)
            return clip.duration

    async def interrupt(self) -> None:
        await self.avatar.interrupt()
