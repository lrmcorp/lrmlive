"""Dashboard admin (brief komponen 5): pantau live, komentar tak terjawab, ambil alih,
stop darurat, log ucapan, laporan."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db import AdminUser, AuditLog, Comment, DemoStep, LiveSession, Order, Product, PushEvent, Utterance, as_utc, utcnow
from ..market.vault import EXPIRING
from ..media import characters as ch
from ..media.compositor import IMAGE_EXT, compose_frame, jpeg, load_still
from ..media.speech import AvatarError
from ..media.stage import Stage
from ..show.orchestrator import CastPlan, RuleViolation
from ..reports import compare, hours_csv, session_report
from ..textutil import err_text
from .shop_api import add_shop_routes

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
COOKIE = "lh_session"
TO_SHIP = ["READY_TO_SHIP", "PROCESSED", "RETRY_SHIP"]  # belum diserahkan ke kurir


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, dk = stored.split("$")
    except ValueError:
        return False
    calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(calc.hex(), dk)


def make_token(secret: str, ttl: int = 12 * 3600) -> str:
    exp = str(int(time.time()) + ttl)
    sig = hmac.new(secret.encode(), exp.encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def check_token(secret: str, token: str | None) -> bool:
    if not token or "." not in token:
        return False
    exp, sig = token.split(".", 1)
    good = hmac.new(secret.encode(), exp.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, good) and exp.isdigit() and int(exp) > time.time()


def make_user_token(secret: str, uid: int, pw_version: int, ttl: int = 12 * 3600) -> str:
    body = f"{uid}.{pw_version}.{int(time.time()) + ttl}"
    return body + "." + hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def read_user_token(secret: str, token: str | None) -> tuple[int, int] | None:
    """(user id, pw_version) kalau tanda tangan cocok dan belum kedaluwarsa."""
    parts = (token or "").split(".")
    if len(parts) != 4 or not all(p.isascii() and p.isdigit() for p in parts[:3]):
        return None
    body = ".".join(parts[:3])
    good = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(parts[3].encode(), good.encode()) or int(parts[2]) <= time.time():
        return None
    return int(parts[0]), int(parts[1])


ROLES = {"pemilik": "Pemilik", "admin": "Admin piket", "packing": "Super Admin 1"}  # kunci "packing" tersimpan di database, jangan diubah
# Super Admin 1 hanya melihat pesanan. Yang tidak ada di daftar ini ditolak, termasuk alamat baru yang ditambahkan nanti.
PACKING_OK = {("GET", "/api/orders"), ("GET", "/api/orders.csv"), ("GET", "/api/orders/rekap"), ("GET", "/api/shops"),
              ("POST", "/api/orders/sync"), ("GET", "/api/resi"), ("POST", "/api/resi/arrange"),
              ("POST", "/api/resi/labels"), ("GET", "/api/resi/pdf"), ("POST", "/api/resi/unprint")}
USERNAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789._-")
# Hash pembanding supaya login dengan username yang tidak ada memakan waktu sama dengan password salah.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def user_out(u: AdminUser) -> dict:
    return {"id": u.id, "username": u.username, "name": u.name, "role": u.role, "role_label": ROLES.get(u.role, u.role),
            "active": u.active, "created_at": as_utc(u.created_at).isoformat() if u.created_at else None,
            "last_login_at": as_utc(u.last_login_at).isoformat() if u.last_login_at else None}


def bootstrap_owner(sm, password_hash: str | None) -> None:
    """Database baru: akun pertama "admin" (pemilik) memakai password admin yang sudah ada di server."""
    with sm() as s:
        if s.scalars(select(AdminUser).limit(1)).first():
            return
        if not password_hash:
            raise RuntimeError("Belum ada akun dashboard dan ADMIN_PASSWORD_HASH belum di-set. "
                               "Buat dengan: python -m livehost.main hash-password")
        s.add(AdminUser(username="admin", name="Admin", role="pemilik", password_hash=password_hash))
        s.commit()


@dataclass
class Ctx:
    settings: object
    sm: object
    bus: object
    orchestrator: object | None = None
    shopee: object | None = None  # ShopeeApp, None kalau partner_id/partner_key belum diisi
    orders: object | None = None  # MarketSync: sinkron pesanan semua toko
    tiktok: object | None = None  # TikTokApp, None kalau app_key/service_id/app_secret belum diisi
    lives: list = field(default_factory=list)  # semua live di proses ini; `orchestrator` yang pertama


PLATFORM = {"shopee": "Shopee", "tiktok": "TikTok"}
# Live yang dituju permintaan ini (?live=tiktok). Kosong: live yang pertama.
LIVE: ContextVar[str] = ContextVar("live", default="")


class PackIn(BaseModel):
    pcs_per_carton: int


class LoginIn(BaseModel):
    username: str = Field("admin", max_length=64)
    password: str = Field(max_length=256)


class UserIn(BaseModel):
    username: str = Field(max_length=64)
    name: str = Field(max_length=200)
    role: str = "admin"
    password: str = Field(max_length=256)


class UserPatch(BaseModel):
    name: str | None = Field(None, max_length=200)
    role: str | None = None
    active: bool | None = None
    password: str | None = Field(None, max_length=256)


class PasswordIn(BaseModel):
    current: str = Field(max_length=256)
    new: str = Field(max_length=256)


class LoginGuard:
    """Batasi tebakan password per alamat IP: setelah 5 gagal, tunggu 1 menit, lalu berlipat sampai 15 menit."""

    def __init__(self, free: int = 5, base: float = 60, cap: float = 900):
        self.free, self.base, self.cap = free, base, cap
        self.fails: dict[str, tuple[int, float]] = {}
        self.lock = threading.Lock()

    def wait_left(self, key: str) -> float:
        with self.lock:
            n, until = self.fails.get(key, (0, 0.0))
            return max(0.0, until - time.monotonic())

    def begin(self, key: str) -> float:
        """Catat satu percobaan SEBELUM password dicek; `ok` menghapusnya. Tanpa ini puluhan tebakan yang dikirim
        bersamaan lolos semua sebelum kegagalan pertama tercatat. Mengembalikan sisa waktu tunggu kalau terkunci."""
        with self.lock:
            left = self.fails.get(key, (0, 0.0))[1] - time.monotonic()
            if left > 0:
                return left
            self._failed(key)
            return 0.0

    def failed(self, key: str) -> None:
        with self.lock:
            self._failed(key)

    def _failed(self, key: str) -> None:
        n, _ = self.fails.get(key, (0, 0.0))
        n += 1
        until = time.monotonic() + (min(self.cap, self.base * 2 ** (n - self.free - 1)) if n > self.free else 0)
        self.fails[key] = (n, until)
        if len(self.fails) > 10000:  # jangan tumbuh tanpa batas
            self.fails.pop(next(iter(self.fails)))

    def ok(self, key: str) -> None:
        with self.lock:
            self.fails.pop(key, None)


def client_ip(request: Request) -> str:
    # Caddy menambahkan IP asli di akhir X-Forwarded-For; app tidak terbuka langsung ke internet.
    xff = request.headers.get("x-forwarded-for", "")
    return xff.split(",")[-1].strip() if xff else (request.client.host if request.client else "?")


class SayIn(BaseModel):
    text: str = Field(max_length=1000)
    comment_id: int | None = None


class ChatIn(BaseModel):
    username: str = Field("", max_length=60)
    text: str = Field(max_length=500)


class ChatModeIn(BaseModel):
    reply: bool


class StopIn(BaseModel):
    reason: str = Field("tombol stop darurat", max_length=200)


class CastIn(BaseModel):
    auto: bool
    size: int = Field(ge=1, le=ch.MAX_CAST)
    ids: list[str] = Field(default=[], max_length=ch.MAX_CAST)
    studio: str = Field(max_length=40)


class CharacterIn(BaseModel):
    id: str = Field(max_length=40)


class BanIn(BaseModel):
    user_id: str = Field(max_length=64)


VIDEO_EXT = (".mp4", ".mov", ".webm")
DEMO_MAX_MB = 100


def demo_still(path: Path):
    """Gambar panel demo untuk pratinjau 360x640; video diwakili frame pertamanya."""
    size = ch.panel_size(360, 640)
    if path.suffix in IMAGE_EXT:
        return load_still(str(path), size)
    png = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                         capture_output=True, check=True, timeout=30).stdout
    return load_still(io.BytesIO(png), size)


def profile(cid: str) -> dict:
    """Detail karakter untuk Pengaturan; sama dengan yang dipakai AI saat live."""
    h = ch.CHARACTERS.get(cid)
    if h is None:
        return {}
    return {"group": h.group, "details": [
        ["Wajah", h.face], ["Rambut", h.hair], ["Pakaian", h.outfit],
        ["Sifat", h.personality], ["Cara bicara", h.speech], ["Cara menjawab", h.answering],
        ["Cara menjelaskan produk", h.explaining], ["Kalimat khas", " ".join(h.phrases)]]}


@lru_cache(maxsize=16)
def _portrait(cid: str) -> bytes:
    """Foto karakter untuk kartu pemilih: kepala dan bahu."""
    return jpeg(ch.portrait(cid), 324)


def create_app(ctx: Ctx) -> FastAPI:
    app = FastAPI(title="Dashboard Host AI", docs_url=None, redoc_url=None, openapi_url=None)
    secret = ctx.settings.session_secret or os.environ.get("SESSION_SECRET")
    if not secret:
        log.warning("SESSION_SECRET kosong: login akan keluar setiap server restart")
        secret = secrets.token_hex(32)
    guard = LoginGuard()
    owner_lock = threading.Lock()
    # Server lama menyimpan password yang diganti dari dashboard di file ini; dipakai sekali untuk akun pertama.
    pw_file = Path(ctx.settings.data_dir) / "secrets" / "admin_password_hash"
    bootstrap_owner(ctx.sm, pw_file.read_text().strip() if pw_file.exists() else ctx.settings.admin_password_hash)

    def audit(user: AdminUser | str, action: str, detail: str = "") -> None:
        with ctx.sm() as s:
            s.add(AuditLog(username=user if isinstance(user, str) else user.username, action=action, detail=detail[:500]))
            s.commit()

    def audit_live(user: AdminUser, action: str, detail: str = "") -> None:
        audit(user, action + (f" ({PLATFORM[current().platform]})" if len(ctx.lives) > 1 else ""), detail)

    def set_session(response: Response, u: AdminUser) -> None:
        response.set_cookie(COOKIE, make_user_token(secret, u.id, u.pw_version), httponly=True, samesite="strict",
                            secure=os.environ.get("COOKIE_SECURE", "1") == "1")

    def user_from(token: str | None) -> AdminUser | None:
        got = read_user_token(secret, token)
        if not got:
            return None
        with ctx.sm() as s:
            u = s.get(AdminUser, got[0])
        # Akun dinonaktifkan atau password diganti: token lama ditolak.
        return u if u and u.active and u.pw_version == got[1] else None

    def auth(request: Request) -> AdminUser:
        u = user_from(request.cookies.get(COOKIE))
        if u is None:
            raise HTTPException(401, "Belum login")
        if u.role == "packing" and (request.method, request.url.path) not in PACKING_OK:
            raise HTTPException(403, "Akun Super Admin 1 hanya bisa membuka pesanan")
        return u

    def owner(u: AdminUser = Depends(auth)) -> AdminUser:
        if u.role != "pemilik":
            raise HTTPException(403, "Hanya pemilik yang bisa melakukan ini")
        return u

    def current():
        """Tombol di dashboard selalu menyebut live yang dituju. Nama yang tidak dikenal ditolak, tidak dialihkan
        ke live lain: salah sasaran berarti menghentikan atau mengisi suara live yang salah."""
        want = LIVE.get()
        if not want:
            return ctx.orchestrator
        o = next((o for o in ctx.lives if o.platform == want), None)
        if o is None:
            raise HTTPException(404, "Live itu tidak ada di server ini. Muat ulang halaman.")
        return o

    def orch():
        o = current()
        if o is None:
            raise HTTPException(409, "Live belum berjalan")
        return o

    def running():
        """Mode siaga punya orchestrator tapi belum ada live: jangan bilang berhasil padahal tidak ada yang diucapkan."""
        o = orch()
        if not o.running:
            raise HTTPException(409, "Live tidak sedang berjalan")
        return o

    def same_origin(headers) -> bool:
        origin = headers.get("origin")
        return not origin or urlparse(origin).netloc == headers.get("host", "")

    @app.middleware("http")
    async def guard_headers(request: Request, call_next):
        LIVE.set(request.query_params.get("live", ""))
        # Aksi yang mengubah data hanya boleh dari halaman dashboard sendiri (subdomain lain tidak bisa memalsukan).
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/api/"):
            if not same_origin(request.headers):
                return PlainTextResponse("Asal permintaan tidak diizinkan", status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Content-Security-Policy",
                                    "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if os.environ.get("COOKIE_SECURE", "1") == "1":
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")  # data pembeli tidak tinggal di cache browser
        elif request.url.path == "/" or request.url.path.endswith((".js", ".css")):
            response.headers.setdefault("Cache-Control", "no-cache")  # versi baru langsung terlihat setelah deploy
        return response

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.post("/api/login")
    async def login(body: LoginIn, request: Request, response: Response):
        username = body.username.strip().lower() or "admin"
        ip = client_ip(request)
        left = guard.begin(ip)
        if left > 0:
            raise HTTPException(429, f"Terlalu banyak percobaan login. Coba lagi dalam {int(left // 60) + 1} menit.")

        def check():
            with ctx.sm() as s:
                u = s.scalars(select(AdminUser).where(AdminUser.username == username)).first()
                ok = verify_password(body.password, u.password_hash if u else _DUMMY_HASH) and u is not None and u.active
                if ok:
                    u.last_login_at = utcnow()
                    s.commit()
                return u if ok else None

        u = await run_in_threadpool(check)
        if u is None:
            await asyncio.sleep(1)  # tidak menahan thread pekerja lain
            raise HTTPException(401, "Nama pengguna atau password salah")
        guard.ok(ip)
        set_session(response, u)
        audit(u, "login")
        return {"ok": True, "user": user_out(u)}

    @app.post("/api/password")
    def change_password(body: PasswordIn, request: Request, response: Response, me: AdminUser = Depends(auth)):
        key = "pw:" + str(me.id)
        if guard.begin(key) > 0:
            raise HTTPException(429, "Terlalu banyak percobaan. Coba lagi beberapa menit lagi.")
        if not verify_password(body.current, me.password_hash):
            raise HTTPException(400, "Password lama salah")
        guard.ok(key)
        check_new_password(body.new)
        if body.new == body.current:
            raise HTTPException(400, "Password baru harus berbeda dari yang lama")
        with ctx.sm() as s:
            u = s.get(AdminUser, me.id)
            u.password_hash = hash_password(body.new)
            u.pw_version += 1
            s.commit()
        set_session(response, u)  # login yang dipakai sekarang tetap jalan, yang lain keluar
        audit(me, "ganti password")
        return {"ok": True}

    @app.get("/api/me")
    def whoami(request: Request):
        # Tanpa auth: halaman memakai ini untuk memilih layar login tanpa memicu error 401 di konsol.
        u = user_from(request.cookies.get(COOKIE))
        return {"logged_in": u is not None, "user": user_out(u) if u else None}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        u = user_from(request.cookies.get(COOKIE))
        if u is not None:
            # Token tidak menyimpan sesi di server; naikkan versinya supaya cookie yang tercuri ikut mati.
            with ctx.sm() as s:
                row = s.get(AdminUser, u.id)
                row.pw_version += 1
                s.commit()
            audit(u, "keluar")
        response.delete_cookie(COOKIE, httponly=True, samesite="strict",
                               secure=os.environ.get("COOKIE_SECURE", "1") == "1")
        return {"ok": True}

    def check_new_password(pw: str) -> None:
        if len(pw) < 10:
            raise HTTPException(400, "Password minimal 10 karakter")

    def check_role(role: str) -> None:
        if role not in ROLES:
            raise HTTPException(400, "Peran harus pemilik, admin, atau packing")

    @app.get("/api/users")
    def users(_: AdminUser = Depends(owner)):
        with ctx.sm() as s:
            return [user_out(u) for u in s.scalars(select(AdminUser).order_by(AdminUser.id))]

    @app.post("/api/users", status_code=201)
    def add_user(body: UserIn, me: AdminUser = Depends(owner)):
        username = body.username.strip().lower()
        if not (3 <= len(username) <= 40) or not set(username) <= USERNAME_OK:
            raise HTTPException(400, "Nama pengguna 3 sampai 40 karakter: huruf kecil, angka, titik, strip, atau garis bawah")
        name = body.name.strip()[:80]
        if not name:
            raise HTTPException(400, "Nama tampilan wajib diisi")
        check_role(body.role)
        check_new_password(body.password)
        with ctx.sm() as s:
            if s.scalars(select(AdminUser).where(AdminUser.username == username)).first():
                raise HTTPException(409, f"Nama pengguna {username} sudah dipakai")
            u = AdminUser(username=username, name=name, role=body.role, password_hash=hash_password(body.password))
            s.add(u)
            try:
                s.commit()
            except IntegrityError:  # dua permintaan bersamaan dengan nama yang sama
                raise HTTPException(409, f"Nama pengguna {username} sudah dipakai")
        audit(me, "tambah akun", f"{username} ({ROLES[body.role]})")
        return user_out(u)

    @app.patch("/api/users/{uid}")
    def edit_user(uid: int, body: UserPatch, me: AdminUser = Depends(owner)):
        with owner_lock, ctx.sm() as s:  # dua pemilik saling menonaktifkan bersamaan tidak boleh lolos dua-duanya
            u = s.get(AdminUser, uid)
            if u is None:
                raise HTTPException(404, "Akun tidak ada")
            changes = []
            if body.name is not None and body.name.strip() and body.name.strip() != u.name:
                u.name = body.name.strip()[:80]
                changes.append("nama")
            demote = body.role is not None and body.role != u.role
            disable = body.active is False and u.active
            if demote:
                check_role(body.role)
            if (demote or disable) and u.role == "pemilik":
                owners = s.scalars(select(AdminUser).where(AdminUser.role == "pemilik", AdminUser.active)).all()
                if len(owners) <= 1:
                    raise HTTPException(400, "Harus ada minimal satu pemilik yang aktif")
            if demote:
                u.role = body.role
                changes.append("peran " + ROLES[body.role])
            if body.active is not None and body.active != u.active:
                u.active = body.active
                u.pw_version += 1  # login lama tidak hidup lagi saat akun diaktifkan kembali
                changes.append("diaktifkan" if body.active else "dinonaktifkan")
            if body.password:
                check_new_password(body.password)
                u.password_hash = hash_password(body.password)
                u.pw_version += 1
                changes.append("reset password")
            s.flush()
            if not s.scalars(select(AdminUser.id).where(AdminUser.role == "pemilik", AdminUser.active)).first():
                s.rollback()
                raise HTTPException(400, "Harus ada minimal satu pemilik yang aktif")
            s.commit()
        if changes:
            audit(me, "ubah akun", f"{u.username}: {', '.join(changes)}")
        return user_out(u)

    @app.get("/api/audit")
    def audit_log(limit: int = Query(100, ge=1, le=500), _: AdminUser = Depends(owner)):
        with ctx.sm() as s:
            rows = s.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 500)))
            return [{"at": as_utc(a.at).isoformat(), "username": a.username, "action": a.action, "detail": a.detail} for a in rows]

    def state_of(o) -> str:
        if not o.running and o.session_id is None and not o.stop_reason:  # mode siaga: belum pernah live
            return "idle"
        return "stopped" if not o.running else "paused" if o.paused else "live"

    @app.get("/api/state", dependencies=[Depends(auth)])
    def state():
        o = current()
        more = {"lives": [{"id": x.platform, "state": state_of(x), "escalated": x.stats["escalated"]} for x in ctx.lives]} if len(ctx.lives) > 1 else {}
        if o is None or state_of(o) == "idle":
            return {"state": "idle", **({"chat_reply": o.chat_reply} if o else {}), **more}
        return {"state": state_of(o), **more,
                "session_id": o.session_id, "is_test": o.is_test, "platform": o.platform,
                "chat_reply": o.chat_reply, "chat_input": hasattr(o.live, "inject"), "focus_item_id": o.focus_item_id,
                "stats": o.stats, "stop_reason": o.stop_reason}

    @app.get("/api/activity", dependencies=[Depends(auth)])
    async def activity():
        return o.activity() if (o := current()) else {"doing": "off"}

    def stage():
        return o.stage if (o := current()) else None

    def image(data: bytes, source: str) -> Response:
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Preview": source})

    @app.get("/api/preview.jpg", dependencies=[Depends(auth)])
    async def preview(cast: str | None = Query(None, max_length=80), studio: str = Query("", max_length=40)):
        """Satu frame layar live. Saat live: frame yang benar-benar dikirim ke Shopee. Selain itu: studio.
        Dengan `cast` (id dipisah koma): contoh host itu sedang bicara, sebelum dipakai."""
        o = current()
        if cast is not None and gpu():
            return image(await host_photo(cast), "foto")
        if gpu() and o.host and getattr(o.compositor, "latest", None) is None:
            return image(await host_photo(o.host["id"]), "foto")
        return image(*await run_in_threadpool(frame_now, cast, studio))

    trials: dict[tuple, Stage] = {}  # contoh host yang sedang dilihat di dashboard

    def sample(cast: list[str], studio: str, panel=None) -> bytes:
        key = (tuple(cast), studio, panel is not None)
        st = trials.pop(key, None) or Stage(cast, studio)
        trials[key] = st  # yang terbaru di belakang
        while len(trials) > 6:
            trials.pop(next(iter(trials)), None)
        st.rehearse()
        return jpeg(compose_frame(st.image(360, 640, panel)), 360)

    def frame_now(cast: str | None, studio: str) -> tuple[bytes, str]:
        o = current()
        if cast is not None:
            ids = cast.split(",")
            if not 1 <= len(set(ids)) == len(ids) <= ch.MAX_CAST or any(i not in ch.CHARACTERS for i in ids):
                raise HTTPException(404, "Host tidak ada")
            return sample(ids, studio), "contoh"
        sent = getattr(o.compositor, "latest", None) if o and o.compositor else None
        if sent is not None:
            return jpeg(sent, 360), "live"
        if stage() is None:
            raise HTTPException(404, "Gambar baru ada setelah live berjalan.")
        return jpeg(compose_frame(stage().image(360, 640)), 360), "studio"

    def gpu():
        return o.gpu if (o := current()) else None

    async def host_photo(cid: str) -> bytes:
        data = await gpu().photo(cid) if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,38}", cid) else None
        if data is None:
            raise HTTPException(404, "Foto host belum bisa dimuat.")
        return data

    @app.get("/api/characters", dependencies=[Depends(auth)])
    async def characters():
        st, o = stage(), current()
        if gpu():
            res = {"kind": "nyata", "selected": o.host["id"] if o.host else None, "available": True, "items": []}
            try:
                res["items"] = [{**h, **profile(h["id"]), "own_voice": o.own_voice(h["id"])} for h in (await gpu().hosts())["hosts"]]
            except AvatarError as e:
                res |= {"available": False, "error": str(e)}
            return res
        return {"kind": "studio", "available": st is not None, "selected": o.cast if st else [], "max": ch.MAX_CAST,
                "plan": {"auto": o.plan.auto, "size": o.plan.size, "ids": o.plan.ids, "studio": o.plan.studio} if st else None,
                "studios": [{"id": k, "name": v["name"]} for k, v in ch.STUDIOS.items()],
                "items": [{"id": c.id, "name": c.name, "gender": c.gender, "origin": c.origin, "look": c.look, **profile(c.id),
                           "own_voice": bool(o and o.own_voice(c.id))} for c in ch.CHARACTERS.values()]}

    @app.get("/api/characters/{cid}.jpg", dependencies=[Depends(auth)])
    async def character_photo(cid: str):
        if gpu():
            return Response(await host_photo(cid), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=60"})
        if cid not in ch.CHARACTERS:
            raise HTTPException(404, "Karakter tidak ada")
        return Response(await run_in_threadpool(_portrait, cid), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/api/character")
    async def pick_character(body: CharacterIn, me: AdminUser = Depends(owner)):
        if gpu():
            try:
                await orch().set_host(body.id)
            except KeyError:
                raise HTTPException(404, "Host tidak ada")
            except RuleViolation as e:
                raise HTTPException(409, str(e))
            except AvatarError as e:
                raise HTTPException(502, str(e))
            audit(me, "ganti karakter", orch().host["name"])
            return {"ok": True}
        raise HTTPException(409, "Server ini memakai host studio. Atur lewat Pengaturan.")

    @app.post("/api/cast")
    async def set_cast(body: CastIn, me: AdminUser = Depends(owner)):
        o = orch()
        if o.stage is None:
            raise HTTPException(409, "Host studio tidak dipakai di server ini.")
        if len(set(body.ids)) != len(body.ids) or any(i not in ch.CHARACTERS for i in body.ids) or body.studio not in ch.STUDIOS:
            raise HTTPException(404, "Host atau studio tidak ada")
        if not body.auto and len(body.ids) != body.size:
            raise HTTPException(422, f"Pilih {body.size} host.")
        plan = CastPlan(body.auto, body.size, body.ids, body.studio)
        try:
            ids = o.choose(plan)
            if o.running and o.compositor:  # digambar dulu di thread lain, supaya siaran tidak tersendat saat berganti
                await run_in_threadpool(ch.warm, ids, o.compositor.w, o.compositor.h, plan.studio)
            o.set_cast(plan)
        except RuleViolation as e:
            raise HTTPException(409, str(e))
        audit_live(me, "atur host", ("otomatis: " if plan.auto else "") + ", ".join(ch.CHARACTERS[i].name for i in o.cast))
        return {"ok": True}

    # Demo produk: foto atau video asli produk per langkah, ditampilkan di layar selama host menjelaskannya.
    demo_dir = ctx.settings.data_dir / "demo"

    @app.get("/api/demos", dependencies=[Depends(auth)])
    def demos():
        with ctx.sm() as s:
            products = [{"item_id": str(p.item_id), "name": p.name} for p in
                        s.scalars(select(Product).where(Product.active).order_by(Product.name))]
            steps = [{"id": d.id, "item_id": str(d.item_id), "text": d.text, "video": not d.media.endswith(IMAGE_EXT)}
                     for d in s.scalars(select(DemoStep).order_by(DemoStep.item_id, DemoStep.id))]
        return {"products": products, "steps": steps}

    @app.post("/api/demos")
    def add_demo(item_id: int = Form(), text: str = Form(min_length=5, max_length=300), file: UploadFile = File(),
                 me: AdminUser = Depends(owner)):
        ext = Path(file.filename or "").suffix.lower()
        if ext not in (*IMAGE_EXT, *VIDEO_EXT):
            raise HTTPException(422, "Berkas harus foto (JPG, PNG, WebP) atau video (MP4, MOV, WebM).")
        with ctx.sm() as s:
            p = s.get(Product, item_id)
            if p is None:
                raise HTTPException(404, "Produk tidak ada")
            name = p.name
        demo_dir.mkdir(parents=True, exist_ok=True)
        out = demo_dir / f"{secrets.token_hex(12)}{ext}"
        try:
            size = 0
            with out.open("xb") as f:
                while chunk := file.file.read(1 << 20):
                    size += len(chunk)
                    if size > DEMO_MAX_MB << 20:
                        raise HTTPException(413, f"Berkas terlalu besar, maksimal {DEMO_MAX_MB} MB.")
                    f.write(chunk)
            demo_still(out)  # memastikan berkas benar-benar bisa dibuka
        except HTTPException:
            out.unlink(missing_ok=True)
            raise
        except Exception:
            out.unlink(missing_ok=True)
            raise HTTPException(422, "Berkas tidak bisa dibuka. Coba simpan ulang sebagai JPG atau MP4.")
        with ctx.sm() as s:
            s.add(DemoStep(item_id=item_id, text=" ".join(text.split()), media=out.name))
            s.commit()
        audit(me, "tambah demo", name)
        return {"ok": True}

    @app.delete("/api/demos/{did}")
    def drop_demo(did: int, me: AdminUser = Depends(owner)):
        with ctx.sm() as s:
            d = s.get(DemoStep, did)
            if d is None:
                raise HTTPException(404, "Langkah tidak ada")
            media, text = d.media, d.text
            s.delete(d)
            s.commit()
        (demo_dir / media).unlink(missing_ok=True)
        audit(me, "hapus demo", text[:80])
        return {"ok": True}

    @app.get("/api/demos/{did}.jpg", dependencies=[Depends(auth)])
    def demo_view(did: int):
        """Tampilan langkah ini di layar live, bersama host yang terpilih."""
        with ctx.sm() as s:
            d = s.get(DemoStep, did)
        if d is None or not (demo_dir / d.media).exists():
            raise HTTPException(404, "Berkas demo tidak ada")
        o, st = current(), stage()
        try:
            panel = demo_still(demo_dir / d.media)
        except Exception:
            raise HTTPException(404, "Berkas demo tidak bisa dibuka")
        return image(sample(o.cast if st else [ch.DEFAULT], o.plan.studio if st else "", panel), "demo")

    @app.get("/api/comments", dependencies=[Depends(auth)])
    def comments(status: str | None = None, limit: int = Query(100, ge=1, le=500)):
        o = orch()
        with ctx.sm() as s:
            q = select(Comment).where(Comment.session_id == o.session_id)
            if status:
                q = q.where(Comment.status.in_(status.split(",")))
            rows = s.scalars(q.order_by(Comment.id.desc()).limit(limit))
            return [{"id": c.id, "username": c.username, "user_id": c.user_id, "text": c.text, "category": c.category,
                     "status": c.status, "reply": c.reply_text, "note": c.admin_note,
                     "received_at": as_utc(c.received_at).isoformat(), "latency_ms": c.latency_ms} for c in rows]

    @app.get("/api/utterances", dependencies=[Depends(auth)])
    def utterances(session_id: int | None = None, limit: int = Query(200, ge=1, le=500)):
        sid = session_id or orch().session_id
        with ctx.sm() as s:
            rows = s.scalars(select(Utterance).where(Utterance.session_id == sid)
                             .order_by(Utterance.id.desc()).limit(limit))
            return [{"id": u.id, "kind": u.kind, "text": u.text, "fact_ids": u.fact_ids, "comment_id": u.comment_id,
                     "at": as_utc(u.created_at).isoformat()} for u in rows]

    # Rute yang menyentuh orchestrator harus async: antrean dan task asyncio tidak aman dari thread lain.
    @app.post("/api/say")
    async def say(body: SayIn, me: AdminUser = Depends(auth)):
        text = body.text.strip()
        if not text:
            raise HTTPException(400, "Teks kosong")
        o = running()
        try:
            o.say_manual(text, body.comment_id)
        except KeyError:
            raise HTTPException(404, "Komentar tidak ada di live ini")
        audit_live(me, "jawab komentar" if body.comment_id else "ambil alih suara", text)
        return {"ok": True}

    @app.post("/api/chat")
    async def chat(body: ChatIn, me: AdminUser = Depends(auth)):
        """Komentar yang diteruskan admin dari layar TikTok, atau diketik untuk latihan."""
        o, text = running(), body.text.strip()
        if not hasattr(o.live, "inject"):
            raise HTTPException(409, "Komentar Shopee sudah masuk otomatis.")
        if not text:
            raise HTTPException(400, "Teks kosong")
        o.live.inject(body.username.strip().lstrip("@") or "kak", text)
        audit_live(me, "teruskan komentar", text)
        return {"ok": True}

    @app.post("/api/chat-mode")
    async def chat_mode(body: ChatModeIn, me: AdminUser = Depends(auth)):
        orch().set_chat_reply(body.reply)
        audit_live(me, "mode chat", "balas chat" if body.reply else "satu arah")
        return {"ok": True}

    @app.post("/api/comments/{cid}/ignore")
    async def ignore(cid: int, me: AdminUser = Depends(auth)):
        try:
            orch().ignore_comment(cid)
        except KeyError:
            raise HTTPException(404, "Komentar tidak ada di live ini")
        audit_live(me, "abaikan komentar", f"komentar #{cid}")
        return {"ok": True}

    @app.post("/api/ban")
    async def ban(body: BanIn, me: AdminUser = Depends(auth)):
        o = running()
        if not (body.user_id.isascii() and body.user_id.isdigit()):
            raise HTTPException(400, "ID penonton tidak valid")
        try:
            await o.ban_user(body.user_id)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Blokir ditolak: {err_text(e)}")
        audit_live(me, "blokir penonton", body.user_id)
        return {"ok": True}

    @app.post("/api/pause")
    async def pause(me: AdminUser = Depends(auth)):
        running().pause()
        audit_live(me, "jeda live")
        return {"ok": True}

    @app.post("/api/resume")
    async def resume(me: AdminUser = Depends(auth)):
        running().resume()
        audit_live(me, "lanjutkan live")
        return {"ok": True}

    @app.post("/api/emergency-stop")
    async def stop(body: StopIn, me: AdminUser = Depends(auth)):
        o = orch()
        if not o.running and o.shopee_session_id is None:
            raise HTTPException(409, "Live belum berjalan")
        await o.emergency_stop(body.reason or "tombol stop darurat")
        audit_live(me, "stop darurat", body.reason or "")
        return {"ok": True}

    @app.get("/api/sessions", dependencies=[Depends(auth)])
    def sessions():
        with ctx.sm() as s:
            return [{"id": x.id, "host_type": x.host_type, "is_test": x.is_test, "title": x.title,
                     "started_at": as_utc(x.started_at).isoformat(),
                     "ended_at": as_utc(x.ended_at).isoformat() if x.ended_at else None}
                    for x in s.scalars(select(LiveSession).order_by(LiveSession.id.desc()))]

    @app.get("/api/report/{sid}", dependencies=[Depends(auth)])
    def report(sid: int):
        try:
            return session_report(ctx.sm, sid)
        except KeyError:
            raise HTTPException(404, "Sesi tidak ada")

    # Bukan "/{sid}.csv": rute JSON di atas menangkap "1.csv" lebih dulu lalu gagal parsing int (422).
    @app.get("/api/report/{sid}/csv", dependencies=[Depends(auth)])
    def report_csv(sid: int):
        try:
            rep = session_report(ctx.sm, sid)
        except KeyError:
            raise HTTPException(404, "Sesi tidak ada")
        return PlainTextResponse(hours_csv(rep), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="laporan-sesi-{sid}.csv"'})

    @app.get("/api/compare", dependencies=[Depends(auth)])
    def cmp():
        return compare(ctx.sm)

    # Toko marketplace: hubungkan banyak toko Shopee dan TikTok Shop, callback login, notifikasi, dan pesanan.
    # state ikut di URL login dan dicek di callback, karena cookie login (SameSite=Strict) tidak terkirim saat
    # Shopee atau TikTok mengalihkan browser kembali ke sini. Kuncinya berbeda dari cookie login, jadi state yang ikut
    # terkirim ke platform tidak bisa dipakai sebagai sesi. state membawa id pemilik yang menekan tombol.
    state_secret = secret + "|market-oauth-state"
    background: set[asyncio.Task] = set()

    def spawn(coro) -> None:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)

    def shopee():
        if ctx.shopee is None:
            raise HTTPException(409, "Shopee belum dikonfigurasi di server (SHOPEE_PARTNER_ID dan partner_key).")
        return ctx.shopee

    def tiktok():
        if ctx.tiktok is None:
            raise HTTPException(409, "TikTok Shop belum dikonfigurasi di server (TIKTOK_APP_KEY, TIKTOK_SERVICE_ID, "
                                     "dan app_secret).")
        return ctx.tiktok

    def state_for(me: AdminUser) -> str:
        return make_user_token(state_secret, me.id, 0, ttl=900)

    def state_user(state: str) -> AdminUser:
        got = read_user_token(state_secret, state)
        u = None
        if got:
            with ctx.sm() as s:
                u = s.get(AdminUser, got[0])
        if u is None or not u.active or u.role != "pemilik":
            raise HTTPException(400, "Tautan login toko tidak valid atau sudah lewat 15 menit. Ulangi dari dashboard.")
        return u

    def back(platform: str, ok: bool, msg: str) -> RedirectResponse:
        q = f"toko={'terhubung' if ok else 'gagal'}&platform={platform}&pesan={quote(msg[:200])}"
        return RedirectResponse(f"/?{q}#pengaturan", status_code=303)

    def shop_out(row) -> dict:
        live = ctx.shopee.live_client().shop_id if (ctx.shopee is not None and row.platform == "shopee") else None
        return {"id": row.id, "platform": row.platform, "shop_id": row.shop_id, "name": row.name or "",
                "region": row.region, "status": row.status, "last_error": row.last_error,
                "last_sync_at": as_utc(row.last_sync_at).isoformat() if row.last_sync_at else None,
                "last_sync_count": row.last_sync_count,
                "connected_at": as_utc(row.connected_at).isoformat() if row.connected_at else None,
                "connected_by": row.connected_by, "is_live": bool(live) and str(live) == row.shop_id}

    @app.get("/api/shops", dependencies=[Depends(auth)])
    def shops():
        st = ctx.settings
        vault = getattr(ctx.orders, "vault", None)
        rows = vault.shops(include_disconnected=False) if vault is not None else []
        from sqlalchemy import case, func

        with ctx.sm() as s:
            last = s.scalars(select(PushEvent).order_by(PushEvent.id.desc()).limit(1)).first()
            plat = func.coalesce(Order.platform, "shopee")
            counts = {(p, sid or ""): {"orders": n, "to_ship": int(t or 0)} for p, sid, n, t in s.execute(
                select(plat, Order.shop_id, func.count(),
                       func.sum(case((Order.status.in_(TO_SHIP), 1), else_=0)))
                .group_by(plat, Order.shop_id))}
        return {
            "shopee": {"configured": ctx.shopee is not None, "sandbox": "test-stable" in st.shopee_base_url,
                       "redirect_url": st.shopee_redirect_url, "push_url": st.shopee_push_url},
            "tiktok": {"configured": ctx.tiktok is not None, "redirect_url": st.tiktok_redirect_url,
                       "webhook_url": st.tiktok_webhook_url},
            "shops": [{**shop_out(r), **counts.get((r.platform, r.shop_id), {"orders": 0, "to_ship": 0})}
                      for r in rows],
            "orders": ctx.orders.status() if ctx.orders is not None else None,
            "last_event": {"platform": last.platform or "shopee", "at": as_utc(last.received_at).isoformat()} if last else None,
        }

    def find_shop(row_id: int):
        vault = getattr(ctx.orders, "vault", None)
        row = vault.by_id(row_id) if vault is not None else None
        if row is None:
            raise HTTPException(404, "Toko tidak ditemukan")
        return row

    @app.post("/api/shops/{row_id}/sync", dependencies=[Depends(auth)])
    async def shop_sync(row_id: int):
        row = find_shop(row_id)
        if row.status != "terhubung":
            raise HTTPException(409, "Toko ini perlu dihubungkan ulang dulu")
        n = await ctx.orders.run_once(row.platform, row.shop_id)
        job = ctx.orders.jobs.get((row.platform, row.shop_id))
        if job is not None and job.last_error:
            raise HTTPException(502, job.last_error)
        return {"ok": True, "changed": n}

    @app.delete("/api/shops/{row_id}")
    def shop_disconnect(row_id: int, me: AdminUser = Depends(owner)):
        row = find_shop(row_id)
        ctx.orders.disconnect(row.platform, row.shop_id)
        audit(me, "putuskan toko", f"{row.platform} {row.name or row.shop_id}")
        return {"ok": True}

    @app.get("/shopee/connect")
    def shopee_connect(me: AdminUser = Depends(owner)):
        redirect = f"{ctx.settings.shopee_redirect_url}?state={state_for(me)}"
        url = shopee().auth_url(redirect)
        audit(me, "hubungkan toko Shopee")
        return RedirectResponse(url, status_code=303)

    @app.get("/shopee/callback")
    async def shopee_callback(state: str = "", code: str = "", shop_id: int = 0, main_account_id: int = 0):
        u = state_user(state)
        if not code or not (shop_id or main_account_id):
            return back("shopee", False, "Shopee tidak mengirim kode login. Ulangi dan pastikan login dengan akun toko.")
        try:
            ids = await shopee().connect(code, shop_id, main_account_id, by=u.username)
        except Exception as e:  # noqa: BLE001
            return back("shopee", False, err_text(e))
        names = [r.name or r.shop_id for r in (ctx.orders.vault.get("shopee", i) for i in ids) if r] \
            if ctx.orders is not None else [str(i) for i in ids]
        audit(u, "toko Shopee terhubung", ", ".join(names))
        if ctx.orders is not None:
            spawn(ctx.orders.run_once("shopee"))
        return back("shopee", True, ", ".join(names))

    async def small_body(request: Request, limit: int = 1_000_000) -> bytes:
        """Notifikasi platform kecil; tolak badan besar sebelum dibaca seluruhnya ke memori."""
        if int(request.headers.get("content-length") or 0) > limit:
            raise HTTPException(413, "Terlalu besar")
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > limit:
                raise HTTPException(413, "Terlalu besar")
        return bytes(buf)

    @app.post("/shopee/push")
    async def shopee_push(request: Request):
        """Shopee hanya menerima alamat yang membalas 2xx dengan body kosong, juga untuk push uji dari tombol Verify.
        Jadi balasannya selalu 200, tapi hanya push dengan tanda tangan sah yang disimpan dan diproses."""
        body = await small_body(request)
        done = Response(status_code=200)
        sig = request.headers.get("authorization")
        if ctx.shopee is None:
            log.warning("Push Shopee diabaikan: SHOPEE_PARTNER_ID atau shopee_partner_key belum diisi")
            return done
        if not ctx.shopee.verify_push(ctx.settings.shopee_push_url, body, sig):
            log.warning("Push Shopee diabaikan: %s", "tanda tangan tidak cocok, cek shopee_push_partner_key" if sig
                        else "tanpa tanda tangan")
            return done
        try:
            msg = json.loads(body or b"{}")
        except ValueError:
            msg = None
        code = (msg.get("code") or 0) if isinstance(msg, dict) else None
        shop_id = msg.get("shop_id") if isinstance(msg, dict) else None
        if not isinstance(code, int) or not isinstance(shop_id, int | None):
            log.warning("Push Shopee diabaikan: isinya tidak dikenali")
            return done
        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
        with ctx.sm() as s:
            ev = PushEvent(code=code, shop_id=shop_id, data=data, platform="shopee")
            s.add(ev)
            s.commit()
            eid = ev.id
        log.info("Push Shopee diterima: kode %s", code)
        if ctx.orders is not None:
            spawn(ctx.orders.handle_shopee_push(eid, code, shop_id, data))
        return done  # balasan lambat atau gagal membuat push dikirim ulang

    @app.get("/tiktok/connect")
    def tiktok_connect(me: AdminUser = Depends(owner)):
        url = tiktok().authorize_url(state_for(me))
        audit(me, "hubungkan toko TikTok")
        return RedirectResponse(url, status_code=303)

    @app.get("/tiktok/callback")
    async def tiktok_callback(state: str = "", code: str = "", error: str = ""):
        u = state_user(state)
        if error or not code:
            msg = "Izin ditolak di TikTok." if error == "auth_denied" else "TikTok tidak mengirim kode login."
            return back("tiktok", False, msg)
        try:
            ids = await tiktok().connect(code, by=u.username)
        except Exception as e:  # noqa: BLE001
            return back("tiktok", False, err_text(e))
        names = [r.name or r.shop_id for r in (ctx.orders.vault.get("tiktok", i) for i in ids) if r] \
            if ctx.orders is not None else ids
        audit(u, "toko TikTok terhubung", ", ".join(names))
        if ctx.orders is not None:
            spawn(ctx.orders.run_once("tiktok"))
        return back("tiktok", True, ", ".join(names))

    @app.post("/tiktok/webhook")
    async def tiktok_webhook(request: Request):
        body = await small_body(request)
        if ctx.tiktok is None or not ctx.tiktok.verify_webhook(body, request.headers.get("authorization")):
            raise HTTPException(401, "Tanda tangan webhook tidak cocok")
        try:
            msg = json.loads(body or b"{}")
        except ValueError:
            raise HTTPException(400, "Body bukan JSON")
        if not isinstance(msg, dict):
            raise HTTPException(400, "Body bukan objek JSON")
        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
        shop_id = str(msg.get("shop_id") or "") or None
        with ctx.sm() as s:
            ev = PushEvent(code=int(msg.get("type") or 0), data={**data, "shop_id": shop_id}, platform="tiktok")
            s.add(ev)
            s.commit()
            eid = ev.id
        if ctx.orders is not None:
            spawn(ctx.orders.handle_tiktok_webhook(eid, shop_id, data))
        return Response(status_code=200)

    def order_query(status=None, q=None, platform=None, shop=None, days=None, date_from=None, date_to=None):
        """Filter yang sama untuk daftar pesanan, rekap per barang, dan unduhan CSV."""
        stmt = select(Order)
        if status:
            stmt = stmt.where(Order.status.in_(status.split(",")))
        if platform == "shopee":
            stmt = stmt.where((Order.platform == "shopee") | Order.platform.is_(None))
        elif platform:
            stmt = stmt.where(Order.platform == platform)
        if shop:
            stmt = stmt.where(Order.shop_id == shop)
        if q and q.strip():
            esc = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{esc}%"
            stmt = stmt.where(Order.order_sn.ilike(like, escape="\\") | Order.tracking_number.ilike(like, escape="\\")
                              | Order.buyer_username.ilike(like, escape="\\"))
        tz = timezone(timedelta(hours=7))  # tanggal dihitung dalam WIB

        def utc(dt: datetime) -> datetime:
            # SQLite menyimpan waktu UTC tanpa zona; Postgres menerima keduanya.
            return dt.astimezone(timezone.utc).replace(tzinfo=None) if ctx.sm.kw["bind"].dialect.name == "sqlite" else dt

        def day(v: str) -> datetime:
            try:
                return datetime.fromisoformat(v[:10]).replace(tzinfo=tz)
            except ValueError:
                raise HTTPException(400, "Tanggal harus berformat TTTT-BB-HH")

        if days:
            if not 1 <= int(days) <= 3660:
                raise HTTPException(400, "Periode tidak valid")
            start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=int(days) - 1)
            stmt = stmt.where(Order.create_time >= utc(start))
        if date_from:
            try:
                stmt = stmt.where(Order.create_time >= utc(day(date_from)))
            except OverflowError:
                raise HTTPException(400, "Tanggal di luar jangkauan")
        if date_to:
            try:
                end = day(date_to) + timedelta(days=1)
            except OverflowError:
                raise HTTPException(400, "Tanggal di luar jangkauan")
            stmt = stmt.where(Order.create_time < utc(end))
        return stmt

    def shop_names(s) -> dict:
        from ..db import MarketShop

        return {(m.platform, m.shop_id): m.name for m in s.scalars(select(MarketShop))}

    def order_out(o: Order, names: dict) -> dict:
        plat = o.platform or "shopee"
        return {"order_sn": o.order_id or o.order_sn, "platform": plat, "shop_id": o.shop_id,
                "shop_name": names.get((plat, o.shop_id or ""), "") or "",
                "status": o.status, "raw_status": o.raw_status,
                "create_time": as_utc(o.create_time).isoformat(),
                "update_time": as_utc(o.update_time).isoformat() if o.update_time else None,
                "ship_by_date": as_utc(o.ship_by_date).isoformat() if o.ship_by_date else None,
                "total_amount": o.total_amount, "currency": o.currency, "cod": o.cod,
                "buyer": o.buyer_username, "carrier": o.shipping_carrier,
                "tracking_number": o.tracking_number, "items": o.items or []}

    @app.get("/api/orders", dependencies=[Depends(auth)])
    def orders(status: str | None = None, q: str | None = None, platform: str | None = None,
               shop: str | None = None, days: int | None = None, date_from: str | None = None,
               date_to: str | None = None, limit: int = Query(200, ge=1, le=500)):
        with ctx.sm() as s:
            names = shop_names(s)
            stmt = order_query(status, q, platform, shop, days, date_from, date_to)
            rows = s.scalars(stmt.order_by(Order.create_time.desc()).limit(min(limit, 500)))
            return [order_out(o, names) for o in rows]

    @app.get("/api/orders.csv", dependencies=[Depends(auth)])
    def orders_csv(status: str | None = None, q: str | None = None, platform: str | None = None,
                   shop: str | None = None, days: int | None = None, date_from: str | None = None,
                   date_to: str | None = None):
        import csv
        import io

        def safe(v):
            # Cegah sel dibaca sebagai rumus di Excel atau Sheets (nama pembeli dan produk berasal dari luar).
            if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r", "\n"):
                return "'" + v
            return v

        tz = timezone(timedelta(hours=7))
        buf = io.StringIO()
        buf.write("\ufeff")  # BOM supaya Excel membaca UTF-8
        w = csv.writer(buf)
        w.writerow(["no_pesanan", "platform", "toko", "tanggal", "status", "pembeli", "kode_barang", "produk",
                    "varian", "pcs", "harga", "total_pesanan", "kurir", "resi"])
        with ctx.sm() as s:
            names = shop_names(s)
            stmt = order_query(status, q, platform, shop, days, date_from, date_to)
            for o in s.scalars(stmt.order_by(Order.create_time.desc()).limit(10000)):
                d = order_out(o, names)
                for it in d["items"] or [{}]:
                    wib = as_utc(o.create_time).astimezone(tz).strftime("%Y-%m-%d %H:%M")
                    w.writerow([safe(x) for x in (
                        d["order_sn"], d["platform"], d["shop_name"] or d["shop_id"], wib,
                        d["status"], d["buyer"] or "", it.get("sku", ""), it.get("name", ""),
                        it.get("variant", ""), it.get("qty", ""), it.get("price", ""), d["total_amount"],
                        d["carrier"] or "", d["tracking_number"] or "")])
        return PlainTextResponse(buf.getvalue(), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": 'attachment; filename="pesanan.csv"'})

    @app.get("/api/orders/rekap", dependencies=[Depends(auth)])
    def orders_rekap(status: str | None = None, q: str | None = None, platform: str | None = None,
                     shop: str | None = None, days: int | None = None, date_from: str | None = None,
                     date_to: str | None = None):
        """Rekap per kode barang: pesanan, pembeli, pcs, nominal, dan karton. Pesanan batal tidak dihitung
        kecuali filter status memintanya."""
        from ..db import SkuPack

        skip = set() if status else {"CANCELLED", "IN_CANCEL", "TO_RETURN", "UNPAID"}
        groups: dict[str, dict] = {}
        with ctx.sm() as s:
            names = shop_names(s)
            packs = {p.sku: p.pcs_per_carton for p in s.scalars(select(SkuPack))}
            stmt = order_query(status, q, platform, shop, days, date_from, date_to)
            n_orders = 0
            for o in s.scalars(stmt.order_by(Order.create_time.desc()).limit(20000)):
                if o.status in skip:
                    continue
                n_orders += 1
                d = order_out(o, names)
                items = d["items"] or []
                fallback = (o.total_amount or 0) / max(1, sum(int(i.get("qty") or 0) for i in items))
                for it in items:
                    sku = (it.get("sku") or "").strip() or f"tanpa-kode:{it.get('name', '')}"
                    g = groups.setdefault(sku, {"sku": sku, "name": it.get("name", ""), "variants": set(),
                                                "orders": [], "buyers": {}, "pcs": 0, "nominal": 0.0})
                    qty = int(it.get("qty") or 0)
                    price = it.get("price")
                    amount = float(price) * qty if price not in (None, "") else fallback * qty
                    if it.get("variant"):
                        g["variants"].add(it["variant"])
                    g["pcs"] += qty
                    g["nominal"] += amount
                    buyer = d["buyer"] or "(tanpa nama)"
                    b = g["buyers"].setdefault(buyer, {"name": buyer, "pcs": 0, "nominal": 0.0, "sns": set()})
                    b["pcs"] += qty
                    b["nominal"] += amount
                    b["sns"].add(d["order_sn"])
                    g["orders"].append({"order_sn": d["order_sn"], "buyer": d["buyer"], "platform": d["platform"],
                                        "shop_name": d["shop_name"], "create_time": d["create_time"],
                                        "status": d["status"], "pcs": qty, "nominal": amount})
        rows = []
        for g in groups.values():
            per = packs.get(g["sku"])
            rows.append({"sku": g["sku"], "name": g["name"], "variants": sorted(g["variants"]),
                         "order_count": len({o["order_sn"] for o in g["orders"]}), "pcs": g["pcs"],
                         "nominal": round(g["nominal"], 2), "pcs_per_carton": per,
                         "cartons": (g["pcs"] // per) if per else None, "loose_pcs": (g["pcs"] % per) if per else None,
                         "buyers": sorted(({"name": b["name"], "pcs": b["pcs"], "nominal": round(b["nominal"], 2),
                                           "orders": len(b["sns"])} for b in g["buyers"].values()),
                                          key=lambda b: -b["nominal"]),
                         "orders": g["orders"][:200]})
        rows.sort(key=lambda r: -r["nominal"])
        return {"rows": rows, "totals": {
            "orders": n_orders, "skus": len(rows), "pcs": sum(r["pcs"] for r in rows),
            "nominal": round(sum(r["nominal"] for r in rows), 2),
            "cartons": sum(r["cartons"] or 0 for r in rows),
            "skus_without_carton": sum(1 for r in rows if not r["pcs_per_carton"])}}

    @app.put("/api/sku-packs/{sku:path}")
    def set_pack(sku: str, body: PackIn, me: AdminUser = Depends(auth)):
        from ..db import SkuPack

        sku = sku.strip()
        if not 1 <= len(sku) <= 120:
            raise HTTPException(400, "Kode barang harus 1 sampai 120 karakter")
        if not 1 <= body.pcs_per_carton <= 100000:
            raise HTTPException(400, "Isi per karton harus 1 sampai 100.000")
        with ctx.sm() as s:
            row = s.get(SkuPack, sku) or SkuPack(sku=sku, pcs_per_carton=body.pcs_per_carton)
            row.pcs_per_carton, row.updated_by, row.updated_at = body.pcs_per_carton, me.username, utcnow()
            s.add(row)
            s.commit()
        audit(me, "isi per karton", f"{sku}: {body.pcs_per_carton} pcs")
        return {"ok": True}

    @app.post("/api/orders/sync", dependencies=[Depends(auth)])
    async def orders_sync():
        if ctx.orders is None:
            raise HTTPException(409, "Belum ada platform yang dikonfigurasi di server")
        n = await ctx.orders.run_once()
        errs = [f"{r.name or r.shop_id}: {r.last_error}" for r in ctx.orders.vault.shops()
                if r.last_error and not r.last_error.startswith(EXPIRING)]
        return {"ok": not errs, "changed": n, "errors": errs}

    add_shop_routes(app, ctx, auth, owner, audit, spawn)

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        # Cookie SameSite=Strict tetap terkirim dari subdomain lain di domain yang sama, jadi asal harus dicek di sini.
        if not same_origin(websocket.headers):
            await websocket.close(code=1008)
            return
        u = user_from(websocket.cookies.get(COOKIE))
        if u is None:
            await websocket.close(code=4401)  # browser melihat 4401 dan kembali ke halaman login
            return
        if u.role == "packing":  # aliran ini berisi komentar dan ucapan live
            await websocket.close(code=1008)
            return
        token = websocket.cookies.get(COOKIE)
        want = websocket.query_params.get("live")
        o = next((o for o in ctx.lives if o.platform == want), None)
        if want and o is None:
            await websocket.close(code=1008)
            return
        bus = o.bus if o else ctx.bus
        q = bus.subscribe()
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=20)
                except asyncio.TimeoutError:
                    ev = {"type": "ping"}
                # Akun dinonaktifkan, password diganti, atau keluar: hentikan aliran data.
                u = await run_in_threadpool(user_from, token)
                if u is None or u.role == "packing":
                    await websocket.close(code=4401)
                    break
                await websocket.send_json(ev)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            bus.unsubscribe(q)

    return app
