"""Shopee Live tiruan untuk demo lokal dan test (tanpa akun, tanpa jaringan).

Meniru metode livestream yang dipakai pengatur alur, dan memunculkan komentar
penonton dari daftar contoh secara acak.
"""

from __future__ import annotations

import asyncio
import itertools
import random
import time

SAMPLE_COMMENTS = [
    ("rina_21", "halo kak"),
    ("budi.s", "kak harganya berapa?"),
    ("sari88", "yang warna hitam ready?"),
    ("dewi_ayu", "ongkir ke surabaya berapa kak"),
    ("andi", "bisa retur ga kalau kekecilan?"),
    ("tika", "ada voucher ga kak"),
    ("joko", "bisa buat nyembuhin asam urat?"),
    ("mega", "ukuran L stoknya masih?"),
    ("fajar", "cek link bio murah banget www.spam.com"),
    ("nia", "kak bahannya apa?"),
    ("lia", "wkwk lucu kakaknya"),
    ("putri", "COD bisa?"),
]


class MockLive:
    def __init__(self, comment_rate_per_min: float = 20.0, seed: int | None = None, time_scale: float = 1.0):
        self.rate = comment_rate_per_min
        self.rng = random.Random(seed)
        self.time_scale = time_scale
        self.session_counter = itertools.count(9001)
        self.sessions: dict[int, dict] = {}
        self.posted: list[str] = []
        self.shown: list[int] = []
        self.banned: set[int] = set()
        self._buffer: list[dict] = []
        self._task: asyncio.Task | None = None
        self.shop_id = 1

    # ---- siklus sesi ----

    async def create_session(self, title: str, cover_image_url: str, description: str, is_test: bool) -> int:
        sid = next(self.session_counter)
        self.sessions[sid] = {"title": title, "is_test": is_test, "status": 0}
        return sid

    async def get_session_detail(self, session_id: int) -> dict:
        return {
            "session_id": session_id,
            "status": self.sessions[session_id]["status"],
            "stream_url_list": [{"push_url": "rtmp://127.0.0.1/live", "push_key": f"mock{session_id}",
                                 "play_url": "", "domain_id": 1}],
        }

    async def start_session(self, session_id: int, domain_id: int) -> dict:
        self.sessions[session_id]["status"] = 1
        self._task = asyncio.create_task(self._generate())
        return {}

    async def end_session(self, session_id: int) -> dict:
        self.sessions[session_id]["status"] = 2
        if self._task:
            self._task.cancel()
        return {}

    async def upload_image(self, path) -> str:
        return "https://example.invalid/cover.jpg"

    # ---- komentar ----

    async def _generate(self) -> None:
        uid = itertools.count(100)
        while True:
            await asyncio.sleep(self.rng.expovariate(self.rate / 60.0) * self.time_scale)
            name, text = self.rng.choice(SAMPLE_COMMENTS)
            self._buffer.append({"user_id": next(uid) if self.rng.random() < 0.3 else hash(name) % 10_000,
                                 "username": name, "comment": text, "create_time": time.time()})

    def inject(self, username: str, text: str, user_id: int | None = None) -> None:
        self._buffer.append({"user_id": user_id or hash(username) % 10_000, "username": username,
                             "comment": text, "create_time": time.time()})

    async def get_latest_comments(self, session_id: int, offset: int = 0, page_size: int = 50) -> list[dict]:
        out, self._buffer = self._buffer[:page_size], self._buffer[page_size:]
        return [c for c in out if c["user_id"] not in self.banned]

    async def post_comment(self, session_id: int, text: str) -> dict:
        self.posted.append(text)
        return {}

    async def ban_user(self, session_id: int, user_id: int) -> dict:
        self.banned.add(int(user_id))
        return {}

    async def add_items(self, session_id: int, item_ids: list[int]) -> dict:
        return {}

    async def show_item(self, session_id: int, item_id: int) -> dict:
        self.shown.append(item_id)
        return {}

    async def get_session_metric(self, session_id: int) -> dict:
        return {"viewers": self.rng.randint(20, 200), "avg_watch_time": self.rng.randint(30, 300)}

    async def get_session_item_metric(self, session_id: int) -> dict:
        return {}
