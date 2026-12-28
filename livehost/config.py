"""Konfigurasi dari environment.

Rahasia (API key, partner key, token, password) TIDAK PERNAH ditulis di repo.
Rahasia dibaca dari variabel environment, atau dari file yang ditunjuk oleh
variabel `<NAMA>_FILE` (cocok untuk Docker secrets / secret manager yang
me-mount file). Lihat `deploy/.env.example`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name) or default  # "NAMA=" yang dibiarkan kosong berarti pakai bawaan


def secret(name: str) -> str | None:
    """Baca rahasia dari `NAME` atau dari file di `NAME_FILE`."""
    path = os.environ.get(f"{name}_FILE")
    if path:
        return Path(path).read_text(encoding="utf-8").strip()
    return os.environ.get(name)


def _bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "ya", "on"}


def _int(name: str, default: int) -> int:
    val = os.environ.get(name)
    return int(val) if val else default


def _float(name: str, default: float) -> float:
    val = os.environ.get(name)
    return float(val) if val else default


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", "sqlite:///data/livehost.db"))

    shopee_partner_id: int = field(default_factory=lambda: _int("SHOPEE_PARTNER_ID", 0))
    shopee_shop_id: int = field(default_factory=lambda: _int("SHOPEE_SHOP_ID", 0))
    shopee_base_url: str = field(
        default_factory=lambda: _env("SHOPEE_BASE_URL", "https://partner.shopeemobile.com")
    )
    # Alamat publik dashboard. Callback otorisasi dan push Shopee diturunkan dari sini kecuali diisi sendiri.
    public_base_url: str = field(default_factory=lambda: _env("PUBLIC_BASE_URL", "https://live.hasseedev.com").rstrip("/"))
    shopee_redirect_url: str = field(default_factory=lambda: _env("SHOPEE_REDIRECT_URL", "") or "")
    shopee_push_url: str = field(default_factory=lambda: _env("SHOPEE_PUSH_URL", "") or "")
    # TikTok Shop. app_secret dibaca dari secret (TIKTOK_APP_SECRET atau TIKTOK_APP_SECRET_FILE).
    # app_key dan service_id boleh dari env atau file (*_FILE), seperti rahasia, supaya bisa diisi di tempat yang sama.
    tiktok_app_key: str = field(default_factory=lambda: secret("TIKTOK_APP_KEY") or "")
    tiktok_service_id: str = field(default_factory=lambda: secret("TIKTOK_SERVICE_ID") or "")
    tiktok_redirect_url: str = field(default_factory=lambda: _env("TIKTOK_REDIRECT_URL", "") or "")
    tiktok_webhook_url: str = field(default_factory=lambda: _env("TIKTOK_WEBHOOK_URL", "") or "")
    # TikTok tidak punya sesi uji. Tanpa nomor izin host AI dari TikTok, live hanya latihan di dashboard, tidak disiarkan.
    tiktok_ai_live_approval_ref: str = field(default_factory=lambda: _env("TIKTOK_AI_LIVE_APPROVAL_REF", "") or "")
    order_sync_interval: int = field(default_factory=lambda: _int("ORDER_SYNC_INTERVAL", 300))
    comment_poll_interval: float = field(default_factory=lambda: _float("COMMENT_POLL_INTERVAL", 1.0))

    # Aturan 6: jangan tayang di toko utama sebelum izin live AI keluar.
    # Default selalu sesi uji. Untuk toko utama keduanya harus diisi.
    allow_main_shop: bool = field(default_factory=lambda: _bool("ALLOW_MAIN_SHOP", False))
    ai_live_approval_ref: str = field(default_factory=lambda: _env("SHOPEE_AI_LIVE_APPROVAL_REF", "") or "")

    kb_sync_interval: int = field(default_factory=lambda: _int("KB_SYNC_INTERVAL", 600))  # <= 900 dtk
    kb_hot_stock_interval: int = field(default_factory=lambda: _int("KB_HOT_STOCK_INTERVAL", 90))
    kb_max_age_sec: int = field(default_factory=lambda: _int("KB_MAX_AGE_SEC", 900))  # 15 menit
    erp_csv_path: str = field(default_factory=lambda: _env("ERP_CSV_PATH", "") or "")

    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "claude"))  # claude | fake
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "claude-opus-5-5"))
    llm_reply_effort: str = field(default_factory=lambda: _env("LLM_REPLY_EFFORT", "low"))
    llm_script_effort: str = field(default_factory=lambda: _env("LLM_SCRIPT_EFFORT", "medium"))

    tts_provider: str = field(default_factory=lambda: _env("TTS_PROVIDER", "null"))  # elevenlabs | piper | null
    elevenlabs_model: str = field(default_factory=lambda: _env("ELEVENLABS_MODEL", "eleven_flash_v2_5"))
    piper_bin: str = field(default_factory=lambda: _env("PIPER_BIN", "piper"))
    piper_model: str = field(default_factory=lambda: _env("PIPER_MODEL", "") or "")
    avatar_provider: str = field(default_factory=lambda: _env("AVATAR_PROVIDER", "builtin"))  # builtin | livetalking | null
    livetalking_url: str = field(default_factory=lambda: _env("LIVETALKING_URL", "http://127.0.0.1:8010"))
    livetalking_control_url: str = field(default_factory=lambda: _env("LIVETALKING_CONTROL_URL", "http://127.0.0.1:8011"))
    livetalking_session: int = field(default_factory=lambda: _int("LIVETALKING_SESSION", 0))
    # Aturan 4: satu avatar hanya untuk satu akun toko.
    avatar_id: str = field(default_factory=lambda: _env("AVATAR_ID", "avatar-sintetis-01"))

    compositor_enabled: bool = field(default_factory=lambda: _bool("COMPOSITOR_ENABLED", False))
    avatar_stream_url: str = field(default_factory=lambda: _env("AVATAR_STREAM_URL", "rtmp://127.0.0.1/live/avatar"))
    video_width: int = field(default_factory=lambda: _int("VIDEO_WIDTH", 720))
    video_height: int = field(default_factory=lambda: _int("VIDEO_HEIGHT", 1280))
    video_fps: int = field(default_factory=lambda: _int("VIDEO_FPS", 25))
    video_bitrate: str = field(default_factory=lambda: _env("VIDEO_BITRATE", "2500k"))

    cta_every_sec: int = field(default_factory=lambda: _int("CTA_EVERY_SEC", 300))
    voucher_every_sec: int = field(default_factory=lambda: _int("VOUCHER_EVERY_SEC", 600))
    greet_min_gap_sec: int = field(default_factory=lambda: _int("GREET_MIN_GAP_SEC", 30))
    reaction_min_gap_sec: int = field(default_factory=lambda: _int("REACTION_MIN_GAP_SEC", 12))
    max_reply_queue: int = field(default_factory=lambda: _int("MAX_REPLY_QUEUE", 8))
    # Pengali kecepatan untuk mode demo/simulasi (1.0 = waktu nyata).
    time_scale: float = field(default_factory=lambda: _float("TIME_SCALE", 1.0))

    dashboard_host: str = field(default_factory=lambda: _env("DASHBOARD_HOST", "127.0.0.1"))
    dashboard_port: int = field(default_factory=lambda: _int("DASHBOARD_PORT", 8080))

    # Rahasia dibaca saat dibutuhkan, tidak disimpan di dataclass agar tidak bocor lewat repr.
    @property
    def shopee_push_partner_key(self) -> str | None:
        """Kunci tanda tangan push (Console: Push Mechanism). Berbeda dari partner_key untuk API."""
        return secret("SHOPEE_PUSH_PARTNER_KEY")

    @property
    def shopee_partner_key(self) -> str | None:
        return secret("SHOPEE_PARTNER_KEY")

    @property
    def elevenlabs_api_key(self) -> str | None:
        return secret("ELEVENLABS_API_KEY")

    @property
    def tiktok_app_secret(self) -> str | None:
        return secret("TIKTOK_APP_SECRET")

    @property
    def tiktok_stream_url(self) -> str:
        return secret("TIKTOK_STREAM_URL") or ""

    @property
    def tiktok_stream_key(self) -> str:
        return secret("TIKTOK_STREAM_KEY") or ""

    @property
    def is_rehearsal_tiktok(self) -> bool:
        return not self.tiktok_ai_live_approval_ref.strip()

    @property
    def token_enc_key(self) -> str | None:
        return secret("TOKEN_ENC_KEY")

    @property
    def admin_password_hash(self) -> str | None:
        return secret("ADMIN_PASSWORD_HASH")

    @property
    def session_secret(self) -> str | None:
        return secret("SESSION_SECRET")

    @property
    def is_test_live(self) -> bool:
        """Sesi live selalu uji, kecuali izin toko utama sudah lengkap."""
        return not (self.allow_main_shop and self.ai_live_approval_ref.strip())


def load_settings() -> Settings:
    s = Settings()
    s.shopee_redirect_url = s.shopee_redirect_url or f"{s.public_base_url}/shopee/callback"
    s.shopee_push_url = s.shopee_push_url or f"{s.public_base_url}/shopee/push"
    s.tiktok_redirect_url = s.tiktok_redirect_url or f"{s.public_base_url}/tiktok/callback"
    s.tiktok_webhook_url = s.tiktok_webhook_url or f"{s.public_base_url}/tiktok/webhook"
    s.data_dir.mkdir(parents=True, exist_ok=True)
    if s.kb_sync_interval > 900:
        raise ValueError("KB_SYNC_INTERVAL tidak boleh lebih dari 900 detik (brief: minimal tiap 15 menit)")
    return s
