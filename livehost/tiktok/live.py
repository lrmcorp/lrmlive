"""Live TikTok. Antarmukanya sama dengan klien live Shopee, jadi pengatur alur tidak perlu tahu platformnya.

TikTok tidak punya API publik untuk memulai live, membaca komentar, atau menyorot produk, jadi:
  - live dibuka dan diakhiri pemilik di TikTok; aplikasi hanya mengirim video ke alamat RTMP yang diberikan TikTok,
  - komentar masuk lewat `inject`, dari kolom chat di dashboard,
  - produk disematkan pemilik di aplikasi TikTok.
"""

from __future__ import annotations

import time
import uuid


class TikTokLive:
    platform = "tiktok"

    def __init__(self, shop_id: int, push_url: str = "", push_key: str = ""):
        self.shop_id, self._url, self._key = shop_id, push_url, push_key
        self._buffer: list[dict] = []

    def inject(self, username: str, text: str) -> None:
        self._buffer.append({"comment_id": uuid.uuid4().hex, "username": username, "comment": text})

    async def get_latest_comments(self, session_id: int) -> list[dict]:
        out, self._buffer = self._buffer, []
        return out

    async def create_session(self, title: str, cover_image_url: str, description: str, is_test: bool) -> int:
        return int(time.time())

    async def get_session_detail(self, session_id: int) -> dict:
        return {"stream_url_list": [{"push_url": self._url, "push_key": self._key}]}

    async def start_session(self, session_id: int, domain_id: int) -> dict:
        return {}

    async def end_session(self, session_id: int) -> dict:
        return {}  # siaran berhenti karena compositor berhenti mengirim video

    async def upload_image(self, path) -> str:
        return ""

    async def add_items(self, session_id: int, item_ids: list[int]) -> dict:
        return {}

    async def show_item(self, session_id: int, item_id: int) -> dict:
        return {}

    async def ban_user(self, session_id: int, user_id: int) -> dict:
        raise RuntimeError("Blokir penonton TikTok langsung di aplikasi TikTok.")

    async def get_session_metric(self, session_id: int) -> dict:
        return {}
