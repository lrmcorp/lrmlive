"""Pengatur host realistis di mesin GPU, berjalan di container yang sama dengan LiveTalking.

LiveTalking memuat satu wajah saat dinyalakan dan tidak punya API untuk menggantinya. Program ini menyalakan
LiveTalking dengan wajah yang dipilih, menyalakannya ulang saat wajah diganti atau prosesnya mati, dan memberi
dashboard lrmlive daftar wajah yang tersedia.

  GET  /hosts            daftar host dan host yang aktif
  GET  /hosts/<id>.jpg   foto host
  POST /active {"id"}    ganti host (LiveTalking dinyalakan ulang)

Hanya untuk jaringan internal Docker: jangan membuka port ini ke publik.
"""

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(os.environ.get("AVATAR_DIR", "/app/data/avatars"))
MODEL = os.environ.get("LIVETALKING_MODEL", "musetalk")
PUSH_URL = os.environ.get("PUSH_URL", "rtmp://relay:1935/live/avatar")
COMMAND = [sys.executable, "app.py", "--transport", "rtmp", "--model", MODEL, "--batch_size",
           os.environ.get("BATCH_SIZE", "8"), "--push_url", PUSH_URL, "--listenport", "8010", "--avatar_id"]
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,38}")


def hosts() -> list[dict]:
    """Host yang sudah siap: host.json ditulis make_host.py paling akhir, setelah semua berkas selesai."""
    out = []
    for p in sorted(ROOT.glob("*/host.json")):
        if ID.fullmatch(p.parent.name):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append({"id": p.parent.name, **{k: str(d.get(k, "")) for k in ("name", "gender", "origin", "look")}})
    return out


class Runner:
    def __init__(self, command: list[str]):
        self.command = command
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.closed = False

    @property
    def active(self) -> str | None:
        try:
            cid = (ROOT / "ACTIVE").read_text().strip()
        except OSError:
            return None
        return cid if ID.fullmatch(cid) and (ROOT / cid / "host.json").exists() else None

    def _stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None

    def _start(self) -> None:
        if self.active and not self.closed:
            self.proc = subprocess.Popen([*self.command, self.active])

    def choose(self, cid: str) -> None:
        with self.lock:
            if cid == self.active and self.proc and self.proc.poll() is None:
                return
            tmp = ROOT / "ACTIVE.tmp"
            tmp.write_text(cid)
            tmp.replace(ROOT / "ACTIVE")
            self._stop()
            self._start()

    def watch(self) -> None:
        while not self.closed:
            with self.lock:
                if self.proc is None or self.proc.poll() is not None:
                    self._start()
            time.sleep(5)

    def close(self, *_) -> None:
        self.closed = True
        self._stop()
        os._exit(0)


def handler(runner: Runner):
    class H(BaseHTTPRequestHandler):
        def send(self, code: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def js(self, code: int, data) -> None:
            self.send(code, json.dumps(data, ensure_ascii=False).encode())

        def do_GET(self):
            if self.path == "/hosts":
                return self.js(200, {"active": runner.active, "hosts": hosts()})
            m = re.fullmatch(r"/hosts/([^/]+)\.jpg", self.path)
            if m and ID.fullmatch(m[1]) and (ROOT / m[1] / "photo.jpg").exists():
                return self.send(200, (ROOT / m[1] / "photo.jpg").read_bytes(), "image/jpeg")
            self.js(404, {"error": "tidak ada"})

        def do_POST(self):
            if self.path != "/active":
                return self.js(404, {"error": "tidak ada"})
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 1000)
                cid = json.loads(self.rfile.read(n))["id"]
            except (ValueError, KeyError, TypeError):
                return self.js(400, {"error": "id wajib diisi"})
            if cid not in [h["id"] for h in hosts()]:
                return self.js(404, {"error": "host tidak ada"})
            runner.choose(cid)
            self.js(200, {"ok": True})

        def log_message(self, *a):
            pass

    return H


def main() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    runner = Runner(COMMAND)
    signal.signal(signal.SIGTERM, runner.close)
    signal.signal(signal.SIGINT, runner.close)
    threading.Thread(target=runner.watch, daemon=True).start()
    if not runner.active:
        print("Belum ada host. Buat dulu dengan make_host.py (lihat deploy/DEPLOY.md bagian 6).", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8011), handler(runner)).serve_forever()


if __name__ == "__main__":
    main()
