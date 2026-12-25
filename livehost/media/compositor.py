"""Compositor video: avatar + klip demo + banner + label "AI" -> RTMP Shopee.

Aturan 2: label "AI" ditanam di setiap frame oleh `compose_frame`. Teks dan
posisi label adalah KONSTANTA di kode ini. Tidak ada variabel environment,
argumen, atau pengaturan dashboard yang bisa mematikannya. Test
`tests/test_label.py` memeriksa piksel label pada frame keluaran.

Aturan 3: sumber video utama selalu avatar yang dirender real time. Klip demo
hanya tampil bersama avatar (avatar tetap terlihat dan bicara). Kalau stream
avatar hilang, compositor TIDAK mengganti dengan rekaman; ia melapor gagal.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

START_SEC, STALL_SEC = 60.0, 15.0  # batas menunggu frame pertama, dan batas macet sesudahnya

# Label AI sengaja berupa konstanta, tidak bisa dikonfigurasi (aturan 2).
AI_LABEL_TEXT = "AI"
AI_LABEL_SUBTEXT = "Host ini adalah AI"
AI_LABEL_MARGIN = 16
AI_LABEL_BG = (220, 30, 60, 235)  # merah, hampir opak
AI_LABEL_FG = (255, 255, 255, 255)


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow lama
        return ImageFont.load_default()


@lru_cache(maxsize=4)
def label_rgba(frame_width: int) -> np.ndarray:
    scale = max(0.6, frame_width / 720)
    big, small = _font(int(44 * scale)), _font(int(20 * scale))
    pad = int(12 * scale)
    tmp = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bw = tmp.textbbox((0, 0), AI_LABEL_TEXT, font=big)
    sw = tmp.textbbox((0, 0), AI_LABEL_SUBTEXT, font=small)
    w = max(bw[2], sw[2]) + 2 * pad
    h = bw[3] + sw[3] + 3 * pad
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=int(10 * scale), fill=AI_LABEL_BG)
    d.text((pad, pad), AI_LABEL_TEXT, font=big, fill=AI_LABEL_FG)
    d.text((pad, bw[3] + 2 * pad), AI_LABEL_SUBTEXT, font=small, fill=AI_LABEL_FG)
    return np.asarray(img)


def _blend(dst: np.ndarray, rgba: np.ndarray, x: int, y: int) -> None:
    h, w = rgba.shape[:2]
    h, w = min(h, dst.shape[0] - y), min(w, dst.shape[1] - x)
    if h <= 0 or w <= 0:
        return
    src = rgba[:h, :w]
    a = src[..., 3:4].astype(np.float32) / 255.0
    region = dst[y : y + h, x : x + w].astype(np.float32)
    dst[y : y + h, x : x + w] = (src[..., :3] * a + region * (1 - a)).astype(np.uint8)


def apply_ai_label(frame: np.ndarray) -> np.ndarray:
    _blend(frame, label_rgba(frame.shape[1]), AI_LABEL_MARGIN, AI_LABEL_MARGIN)
    return frame


@lru_cache(maxsize=16)
def _banner_rgba(text: str, width: int) -> np.ndarray:
    font = _font(max(18, width // 26))
    tmp = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bb = tmp.textbbox((0, 0), text, font=font)
    h = bb[3] + 24
    img = Image.new("RGBA", (width, h), (0, 0, 0, 170))
    ImageDraw.Draw(img).text((16, 12), text, font=font, fill=(255, 230, 80, 255))
    return np.asarray(img)


def compose_frame(avatar: np.ndarray, clip: np.ndarray | None = None, banner: str | None = None) -> np.ndarray:
    """Susun satu frame keluaran. Label AI selalu ditambahkan di akhir."""
    h, w = avatar.shape[:2]
    if clip is not None:
        out = clip.copy()
        # avatar tetap tampil (picture-in-picture, kanan bawah, 40% lebar)
        pw, ph = int(w * 0.4), int(h * 0.4)
        small = np.asarray(Image.fromarray(avatar).resize((pw, ph)))
        x, y = w - pw - 16, h - ph - 16
        out[y : y + ph, x : x + pw] = small
    else:
        out = avatar.copy()
    if banner:
        b = _banner_rgba(banner, w)
        _blend(out, b, 0, int(h * 0.72))
    return apply_ai_label(out)


@dataclass
class ClipState:
    proc: subprocess.Popen
    until: float


class Compositor:
    """Proses frame di thread terpisah; ffmpeg untuk decode/encode."""

    def __init__(self, avatar_url: str, width: int, height: int, fps: int, bitrate: str, on_failure=None):
        self.avatar_url, self.w, self.h, self.fps, self.bitrate = avatar_url, width, height, fps, bitrate
        self.on_failure = on_failure
        self._clip: ClipState | None = None
        self._banner: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.frames_out = 0
        self._procs: tuple = ()
        self._deadline = 0.0
        self.running = False

    def _decoder(self, src: str, extra: list[str] | None = None) -> subprocess.Popen:
        cmd = ["ffmpeg", "-loglevel", "error", *(extra or []), "-i", src, "-an",
               "-vf", f"scale={self.w}:{self.h}:force_original_aspect_ratio=increase,crop={self.w}:{self.h},fps={self.fps}",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def _encoder(self, push_url: str) -> subprocess.Popen:
        cmd = ["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{self.w}x{self.h}",
               "-r", str(self.fps), "-i", "-", "-i", self.avatar_url, "-map", "0:v", "-map", "1:a?",
               "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-b:v", self.bitrate,
               "-g", str(self.fps * 2), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
               "-f", "flv", push_url]
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def start(self, push_url: str) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(push_url,), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            if self._thread.is_alive():  # macet membaca avatar atau menulis RTMP: siaran harus benar-benar berhenti
                self._kill()
                self._thread.join(timeout=5)

    def _kill(self) -> None:
        for p in self._procs:
            p.kill()
        self.hide_clip()

    def _watch(self) -> None:
        """Stream yang diam tanpa menutup koneksi tidak memberi galat; putuskan supaya live berhenti (aturan 3)."""
        while self.running and not self._stop.wait(0.5):
            if self.running and time.monotonic() > self._deadline:
                log.error("Tidak ada frame baru, proses video diputus")
                self._kill()
                return

    def show_clip(self, path: str, seconds: float) -> None:
        self.hide_clip()
        self._clip = ClipState(self._decoder(path), time.monotonic() + seconds)

    def hide_clip(self) -> None:
        clip, self._clip = self._clip, None  # dipanggil dari dua thread: ambil sekali
        if clip:
            clip.proc.kill()

    def set_banner(self, text: str | None) -> None:
        self._banner = text

    def _run(self, push_url: str) -> None:
        size = self.w * self.h * 3
        dec = None
        try:
            dec = self._decoder(self.avatar_url)
            enc = self._encoder(push_url)
        except OSError as e:  # ffmpeg tidak terpasang: tanpa ini live jalan tanpa gambar dan tanpa peringatan
            if dec:
                dec.kill()
            if self.on_failure:
                self.on_failure(f"ffmpeg tidak bisa dijalankan: {e}")
            return
        self._procs = (dec, enc)
        self._deadline = time.monotonic() + START_SEC
        self.running = True
        threading.Thread(target=self._watch, daemon=True).start()
        reason = "dihentikan"
        try:
            while not self._stop.is_set():
                raw = dec.stdout.read(size)
                if len(raw) < size:
                    reason = "stream avatar terputus"
                    break
                avatar = np.frombuffer(raw, np.uint8).reshape(self.h, self.w, 3)
                clip, state = None, self._clip
                if state:
                    craw = state.proc.stdout.read(size)
                    if len(craw) < size or time.monotonic() > state.until:
                        if self._clip is state:
                            self.hide_clip()
                    else:
                        clip = np.frombuffer(craw, np.uint8).reshape(self.h, self.w, 3)
                frame = compose_frame(avatar, clip, self._banner)
                enc.stdin.write(frame.tobytes())
                self.frames_out += 1
                self._deadline = time.monotonic() + STALL_SEC
        except (BrokenPipeError, OSError) as e:
            reason = f"encoder/RTMP gagal: {e}"
        except Exception as e:  # error apa pun harus menghentikan live, jangan mati diam-diam
            reason = f"compositor error: {type(e).__name__}: {e}"
        finally:
            self.running = False
            self.hide_clip()
            dec.kill()
            dec.wait()  # jangan tinggalkan proses zombie
            try:  # tutup encoder dengan rapi agar stream/file ditutup benar
                enc.stdin.close()
                enc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                enc.kill()
            if not self._stop.is_set() and reason != "dihentikan" and self.on_failure:
                self.on_failure(reason)
