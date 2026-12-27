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

import io
import logging
import os
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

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


def jpeg(frame: np.ndarray, width: int) -> bytes:
    """Frame untuk layar pratinjau dashboard."""
    img = Image.fromarray(frame)
    if img.width > width:
        img = img.resize((width, round(img.height * width / img.width)), Image.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=78)
    return buf.getvalue()


IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")


def load_still(path, size: tuple[int, int]) -> np.ndarray:
    with Image.open(path) as img:
        return np.asarray(ImageOps.fit(ImageOps.exif_transpose(img).convert("RGB"), size, Image.LANCZOS))


@dataclass
class ClipState:
    proc: subprocess.Popen | None
    until: float
    size: tuple[int, int]
    still: np.ndarray | None = None  # foto, tidak perlu ffmpeg


class Compositor:
    """Proses frame di thread terpisah; ffmpeg untuk decode/encode."""

    def __init__(self, avatar_url: str, width: int, height: int, fps: int, bitrate: str, on_failure=None, source=None):
        self.avatar_url, self.w, self.h, self.fps, self.bitrate = avatar_url, width, height, fps, bitrate
        self.on_failure = on_failure
        # `source` (Stage): frame dan suara dirender di proses ini. Tanpa itu, avatar dibaca dari `avatar_url`.
        self.source = source
        self.latest: np.ndarray | None = None  # frame terakhir yang dikirim, untuk layar pratinjau dashboard
        self._clip: ClipState | None = None
        self._banner: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.frames_out = 0
        self._procs: tuple = ()
        self._deadline = 0.0
        self.running = False

    def _decoder(self, src: str, extra: list[str] | None = None, size: tuple[int, int] | None = None) -> subprocess.Popen:
        w, h = size or (self.w, self.h)
        cmd = ["ffmpeg", "-loglevel", "error", *(extra or []), "-i", src, "-an",
               "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={self.fps}",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def _encoder(self, push_url: str, audio_fd: int | None = None) -> subprocess.Popen:
        audio = ["-i", self.avatar_url]
        if audio_fd is not None:
            from .stage import RATE

            # Tanpa probesize kecil, ffmpeg menunggu banyak suara sebelum membaca gambar lagi: saling menunggu.
            audio = ["-probesize", "32", "-analyzeduration", "0", "-thread_queue_size", "512", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", f"pipe:{audio_fd}"]
        cmd = ["ffmpeg", "-loglevel", "error", "-probesize", "32", "-analyzeduration", "0", "-thread_queue_size", "64",
               "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{self.w}x{self.h}", "-r", str(self.fps), "-i", "-", *audio, "-map", "0:v", "-map", "1:a?",
               "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-b:v", self.bitrate,
               "-g", str(self.fps * 2), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
               "-f", "flv", push_url]
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                pass_fds=() if audio_fd is None else (audio_fd,))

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

    def _run_source(self, push_url: str) -> None:
        """Avatar dirender di proses ini: frame dan suara dihitung per 1/fps detik, jadi keduanya selalu selaras."""
        from .stage import RATE

        r, w = os.pipe()
        try:
            enc = self._encoder(push_url, r)
        except OSError as e:
            os.close(w)
            if self.on_failure:
                self.on_failure(f"ffmpeg tidak bisa dijalankan: {e}")
            return
        finally:
            os.close(r)
        self._procs = (enc,)
        self._deadline = time.monotonic() + START_SEC
        self.running = True
        self.source.audio_wanted = True
        # Suara ditulis thread sendiri: ffmpeg membaca gambar dan suara bergantian, satu thread bisa saling menunggu.
        chunks: queue.Queue = queue.Queue(maxsize=self.fps * 10)

        def pump() -> None:
            try:
                while (b := chunks.get()) is not None:
                    while b:
                        b = b[os.write(w, b):]
            except OSError:
                pass  # encoder mati; thread gambar yang melaporkan
            finally:
                os.close(w)

        audio = threading.Thread(target=pump, daemon=True)
        audio.start()
        threading.Thread(target=self._watch, daemon=True).start()
        reason = "dihentikan"
        try:
            self.source.warm(self.w, self.h)
            t0, i, sent = time.monotonic(), 0, 0
            data = None
            while not self._stop.is_set():
                late = time.monotonic() - (t0 + i / self.fps)
                if late < 0:
                    time.sleep(-late)
                if late > 5:  # server sempat berhenti lama: mulai hitungan baru, jangan mengejar ratusan frame
                    t0, i, sent = time.monotonic(), 0, 0
                if data is None or late < 1.5 / self.fps:
                    self.latest = compose_frame(self.source.image(self.w, self.h, self._clip_frame()), None, self._banner)
                    data = self.latest.tobytes()
                enc.stdin.write(data)  # tertinggal: kirim ulang frame terakhir supaya siaran tetap waktu nyata
                i += 1
                want = i * RATE // self.fps
                chunks.put(self.source.pcm(want - sent), timeout=STALL_SEC)
                sent = want
                self.frames_out += 1
                self._deadline = time.monotonic() + STALL_SEC
        except (OSError, queue.Full) as e:
            reason = f"encoder/RTMP gagal: {e or type(e).__name__}"
        except Exception as e:  # error apa pun harus menghentikan live, jangan mati diam-diam
            reason = f"compositor error: {type(e).__name__}: {e}"
        finally:
            self.running = False
            self.latest = None
            self.source.audio_wanted = False
            self.hide_clip()
            try:
                chunks.put_nowait(None)
            except queue.Full:
                enc.kill()
            try:
                enc.stdin.close()
                enc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                enc.kill()
                enc.wait()
            if not self._stop.is_set() and self.on_failure:
                self.on_failure(reason)

    def _clip_frame(self) -> np.ndarray | None:
        state = self._clip
        if state is None:
            return None
        w, h = state.size
        raw = b"" if state.proc is None else state.proc.stdout.read(w * h * 3)
        if time.monotonic() > state.until or state.proc is not None and len(raw) < w * h * 3:
            if self._clip is state:
                self.hide_clip()
            return None
        return state.still if state.proc is None else np.frombuffer(raw, np.uint8).reshape(h, w, 3)

    def show_clip(self, path: str, seconds: float) -> None:
        """Tampilkan foto atau video demo. Di studio: panel di depan host. Dengan LiveTalking: layar penuh, host mengecil."""
        from .characters import panel_size

        size = panel_size(self.w, self.h) if self.source is not None else (self.w, self.h)
        until = time.monotonic() + seconds
        if path.lower().endswith(IMAGE_EXT):
            new = ClipState(None, until, size, load_still(path, size))
        else:
            new = ClipState(self._decoder(path, ["-stream_loop", "-1"], size), until, size)
        self.hide_clip()
        self._clip = new

    def hide_clip(self) -> None:
        clip, self._clip = self._clip, None  # dipanggil dari dua thread: ambil sekali
        if clip and clip.proc:
            clip.proc.kill()

    def set_banner(self, text: str | None) -> None:
        self._banner = text

    def _run(self, push_url: str) -> None:
        if self.source is not None:
            return self._run_source(push_url)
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
                frame = compose_frame(avatar, self._clip_frame(), self._banner)
                self.latest = frame
                enc.stdin.write(frame.tobytes())
                self.frames_out += 1
                self._deadline = time.monotonic() + STALL_SEC
        except (BrokenPipeError, OSError) as e:
            reason = f"encoder/RTMP gagal: {e}"
        except Exception as e:  # error apa pun harus menghentikan live, jangan mati diam-diam
            reason = f"compositor error: {type(e).__name__}: {e}"
        finally:
            self.running = False
            self.latest = None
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
