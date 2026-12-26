"""Keluaran RTMP LiveTalking lewat ffmpeg, pengganti streamout/rtmp.py (aslinya butuh python_rtmpstream yang harus
dikompilasi). Gambar lewat stdin dan suara lewat pipe, masing-masing dengan thread sendiri supaya tidak saling menunggu."""

import os
import queue
import subprocess
import threading
import time

import cv2
import numpy as np

from registry import register
from streamout.base_output import BaseOutput
from utils.logger import logger

FPS = 25


@register("streamout", "rtmp")
class RTMPOutput(BaseOutput):
    def __init__(self, opt=None, parent=None, **kwargs):
        super().__init__(opt, parent)
        self.url = opt.push_url
        self.proc = None
        self.early = []  # suara yang datang sebelum frame pertama

    def start(self) -> None:
        pass

    def _open(self, h: int, w: int) -> None:
        r, wfd = os.pipe()
        cmd = ["ffmpeg", "-loglevel", "error",
               "-probesize", "32", "-analyzeduration", "0", "-thread_queue_size", "64",
               "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(FPS), "-i", "-",
               "-probesize", "32", "-analyzeduration", "0", "-thread_queue_size", "512",
               "-f", "s16le", "-ar", "16000", "-ac", "1", "-i", f"pipe:{r}",
               "-map", "0:v", "-map", "1:a", "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2",
               "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-g", "25",
               "-b:v", "4000k", "-c:a", "aac", "-b:a", "128k", "-f", "flv", self.url]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, pass_fds=(r,))
        os.close(r)
        self.video, self.audio = queue.Queue(FPS), queue.Queue(FPS * 20)
        threading.Thread(target=self._pump, args=(self.video, self.proc.stdin.fileno()), daemon=True).start()
        threading.Thread(target=self._pump, args=(self.audio, wfd), daemon=True).start()
        self.t0, self.n = time.perf_counter(), 0
        for a in self.early:
            self.audio.put(a)
        self.early = []

    @staticmethod
    def _pump(q, fd) -> None:
        try:
            while (b := q.get()) is not None:
                b = memoryview(b)
                while b:
                    b = b[os.write(fd, b):]
            os.close(fd)
        except OSError:
            pass  # ffmpeg mati; push_video_frame yang menghentikan proses

    def push_video_frame(self, frame) -> None:
        if self.proc is None:
            self._open(*frame.shape[:2])
        if self.proc.poll() is not None:
            logger.error("ffmpeg berhenti (kode %s)", self.proc.returncode)
            os._exit(1)  # host_server.py menyalakan ulang; compositor lrmlive menghentikan live dengan alasan jelas
        # LiveTalking meminta namanya tampil di siaran; tulisan bawaannya di kiri atas tertutup label AI.
        frame = np.ascontiguousarray(frame).copy()
        cv2.putText(frame, "LiveTalking", (12, frame.shape[0] - 14), cv2.FONT_HERSHEY_SIMPLEX, .5, (200, 200, 200), 1, cv2.LINE_AA)
        self.video.put(frame.tobytes(), timeout=20)
        delay = self.t0 + self.n / FPS - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        self.n += 1

    def push_audio_frame(self, frame, eventpoint=None) -> None:
        b = frame.astype(np.int16).tobytes()
        if self.proc is None:
            self.early.append(b)
        else:
            self.audio.put(b, timeout=20)
        self.parent.notify(eventpoint)

    def stop(self) -> None:
        if self.proc:
            self.video.put(None)
            self.audio.put(None)
