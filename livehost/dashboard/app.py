"""Dashboard admin (brief komponen 5): pantau live, komentar tak terjawab, ambil alih,
stop darurat, log ucapan, laporan."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select

from ..db import AdminUser, AuditLog, Comment, LiveSession, Order, PushEvent, Utterance, as_utc, utcnow
from ..reports import compare, hours_csv, session_report

STATIC = Path(__file__).parent / "static"
COOKIE = "lh_session"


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
    if len(parts) != 4 or not all(p.isdigit() for p in parts[:3]):
        return None
    body = ".".join(parts[:3])
    good = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(parts[3], good) or int(parts[2]) <= time.time():
        return None
    return int(parts[0]), int(parts[1])


ROLES = {"pemilik": "Pemilik", "admin": "Admin piket"}
USERNAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789._-")
# Hash pembanding supaya login dengan username yang tidak ada memakan waktu sama dengan password salah.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def user_out(u: AdminUser) -> dict:
    return {"id": u.id, "username": u.username, "name": u.name, "role": u.role, "role_label": ROLES.get(u.role, u.role),
            "active": u.active, "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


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


class PackIn(BaseModel):
    pcs_per_carton: int


class LoginIn(BaseModel):
    username: str = "admin"
    password: str


class UserIn(BaseModel):
    username: str
    name: str
    role: str = "admin"
    password: str


class UserPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    active: bool | None = None
    password: str | None = None


class PasswordIn(BaseModel):
    current: str
    new: str


class SayIn(BaseModel):
    text: str
    comment_id: int | None = None


class StopIn(BaseModel):
    reason: str = "tombol stop darurat"


class BanIn(BaseModel):
    user_id: str


def create_app(ctx: Ctx) -> FastAPI:
    app = FastAPI(title="Dashboard Host AI", docs_url=None, redoc_url=None)
    secret = ctx.settings.session_secret or os.environ.get("SESSION_SECRET") or secrets.token_hex(32)
    # Server lama menyimpan password yang diganti dari dashboard di file ini; dipakai sekali untuk akun pertama.
    pw_file = Path(ctx.settings.data_dir) / "secrets" / "admin_password_hash"
    bootstrap_owner(ctx.sm, pw_file.read_text().strip() if pw_file.exists() else ctx.settings.admin_password_hash)

    def audit(user: AdminUser | str, action: str, detail: str = "") -> None:
        with ctx.sm() as s:
            s.add(AuditLog(username=user if isinstance(user, str) else user.username, action=action, detail=detail[:500]))
            s.commit()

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
        return u

    def owner(u: AdminUser = Depends(auth)) -> AdminUser:
        if u.role != "pemilik":
            raise HTTPException(403, "Hanya pemilik yang bisa melakukan ini")
        return u

    def orch():
        if ctx.orchestrator is None:
            raise HTTPException(409, "Live belum berjalan")
        return ctx.orchestrator

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.post("/api/login")
    def login(body: LoginIn, response: Response):
        username = body.username.strip().lower() or "admin"
        with ctx.sm() as s:
            u = s.scalars(select(AdminUser).where(AdminUser.username == username)).first()
            ok = verify_password(body.password, u.password_hash if u else _DUMMY_HASH) and u is not None and u.active
            if not ok:
                time.sleep(1)
                raise HTTPException(401, "Nama pengguna atau password salah")
            u.last_login_at = utcnow()
            s.commit()
        set_session(response, u)
        audit(u, "login")
        return {"ok": True, "user": user_out(u)}

    @app.post("/api/password")
    def change_password(body: PasswordIn, response: Response, me: AdminUser = Depends(auth)):
        if not verify_password(body.current, me.password_hash):
            time.sleep(1)
            raise HTTPException(400, "Password lama salah")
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
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    def check_new_password(pw: str) -> None:
        if len(pw) < 10:
            raise HTTPException(400, "Password minimal 10 karakter")

    def check_role(role: str) -> None:
        if role not in ROLES:
            raise HTTPException(400, "Peran harus pemilik atau admin")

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
            s.commit()
        audit(me, "tambah akun", f"{username} ({ROLES[body.role]})")
        return user_out(u)

    @app.patch("/api/users/{uid}")
    def edit_user(uid: int, body: UserPatch, me: AdminUser = Depends(owner)):
        with ctx.sm() as s:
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
                changes.append("diaktifkan" if body.active else "dinonaktifkan")
            if body.password:
                check_new_password(body.password)
                u.password_hash = hash_password(body.password)
                u.pw_version += 1
                changes.append("reset password")
            s.commit()
        if changes:
            audit(me, "ubah akun", f"{u.username}: {', '.join(changes)}")
        return user_out(u)

    @app.get("/api/audit")
    def audit_log(limit: int = 100, _: AdminUser = Depends(owner)):
        with ctx.sm() as s:
            rows = s.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 500)))
            return [{"at": a.at.isoformat(), "username": a.username, "action": a.action, "detail": a.detail} for a in rows]

    @app.get("/api/state", dependencies=[Depends(auth)])
    def state():
        o = ctx.orchestrator
        if o is None:
            return {"state": "idle"}
        return {"state": "stopped" if not o.running else ("paused" if o.paused else "live"),
                "session_id": o.session_id, "is_test": ctx.settings.is_test_live, "focus_item_id": o.focus_item_id,
                "stats": o.stats, "stop_reason": o.stop_reason}

    @app.get("/api/comments", dependencies=[Depends(auth)])
    def comments(status: str | None = None, limit: int = 100):
        o = orch()
        with ctx.sm() as s:
            q = select(Comment).where(Comment.session_id == o.session_id)
            if status:
                q = q.where(Comment.status.in_(status.split(",")))
            rows = s.scalars(q.order_by(Comment.id.desc()).limit(limit))
            return [{"id": c.id, "username": c.username, "user_id": c.user_id, "text": c.text, "category": c.category,
                     "status": c.status, "reply": c.reply_text, "note": c.admin_note,
                     "received_at": c.received_at.isoformat(), "latency_ms": c.latency_ms} for c in rows]

    @app.get("/api/utterances", dependencies=[Depends(auth)])
    def utterances(session_id: int | None = None, limit: int = 200):
        sid = session_id or orch().session_id
        with ctx.sm() as s:
            rows = s.scalars(select(Utterance).where(Utterance.session_id == sid)
                             .order_by(Utterance.id.desc()).limit(limit))
            return [{"id": u.id, "kind": u.kind, "text": u.text, "fact_ids": u.fact_ids, "comment_id": u.comment_id,
                     "at": u.created_at.isoformat()} for u in rows]

    @app.post("/api/say")
    def say(body: SayIn, me: AdminUser = Depends(auth)):
        text = body.text.strip()
        if not text:
            raise HTTPException(400, "Teks kosong")
        orch().say_manual(text, body.comment_id)
        audit(me, "jawab komentar" if body.comment_id else "ambil alih suara", text)
        return {"ok": True}

    @app.post("/api/comments/{cid}/ignore")
    def ignore(cid: int, me: AdminUser = Depends(auth)):
        orch().ignore_comment(cid)
        audit(me, "abaikan komentar", f"komentar #{cid}")
        return {"ok": True}

    @app.post("/api/ban")
    async def ban(body: BanIn, me: AdminUser = Depends(auth)):
        await orch().ban_user(body.user_id)
        audit(me, "blokir penonton", body.user_id)
        return {"ok": True}

    @app.post("/api/pause")
    def pause(me: AdminUser = Depends(auth)):
        orch().pause()
        audit(me, "jeda live")
        return {"ok": True}

    @app.post("/api/resume")
    def resume(me: AdminUser = Depends(auth)):
        orch().resume()
        audit(me, "lanjutkan live")
        return {"ok": True}

    @app.post("/api/emergency-stop")
    async def stop(body: StopIn, me: AdminUser = Depends(auth)):
        await orch().emergency_stop(body.reason or "tombol stop darurat")
        audit(me, "stop darurat", body.reason or "")
        return {"ok": True}

    @app.get("/api/sessions", dependencies=[Depends(auth)])
    def sessions():
        with ctx.sm() as s:
            return [{"id": x.id, "host_type": x.host_type, "is_test": x.is_test, "title": x.title,
                     "started_at": x.started_at.isoformat(), "ended_at": x.ended_at.isoformat() if x.ended_at else None}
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
        return RedirectResponse(f"/?{q}#pesanan", status_code=303)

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
                       func.sum(case((Order.status.in_(["READY_TO_SHIP", "RETRY_SHIP"]), 1), else_=0)))
                .group_by(plat, Order.shop_id))}
        return {
            "shopee": {"configured": ctx.shopee is not None, "sandbox": "test-stable" in st.shopee_base_url,
                       "redirect_url": st.shopee_redirect_url, "push_url": st.shopee_push_url},
            "tiktok": {"configured": ctx.tiktok is not None, "redirect_url": st.tiktok_redirect_url,
                       "webhook_url": st.tiktok_webhook_url},
            "shops": [{**shop_out(r), **counts.get((r.platform, r.shop_id), {"orders": 0, "to_ship": 0})}
                      for r in rows],
            "orders": ctx.orders.status() if ctx.orders is not None else None,
            "last_event": {"platform": last.platform or "shopee", "at": last.received_at.isoformat()} if last else None,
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
            return back("shopee", False, str(e))
        names = [r.name or r.shop_id for r in (ctx.orders.vault.get("shopee", i) for i in ids) if r] \
            if ctx.orders is not None else [str(i) for i in ids]
        audit(u, "toko Shopee terhubung", ", ".join(names))
        if ctx.orders is not None:
            spawn(ctx.orders.run_once("shopee"))
        return back("shopee", True, ", ".join(names))

    @app.post("/shopee/push")
    async def shopee_push(request: Request):
        body = await request.body()
        if ctx.shopee is None or not ctx.shopee.verify_push(ctx.settings.shopee_push_url, body,
                                                            request.headers.get("authorization")):
            raise HTTPException(401, "Tanda tangan push tidak cocok")
        try:
            msg = json.loads(body or b"{}")
        except ValueError:
            raise HTTPException(400, "Body bukan JSON")
        code = int(msg.get("code") or 0)
        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
        with ctx.sm() as s:
            ev = PushEvent(code=code, shop_id=msg.get("shop_id"), data=data, platform="shopee")
            s.add(ev)
            s.commit()
            eid = ev.id
        if ctx.orders is not None:
            spawn(ctx.orders.handle_shopee_push(eid, code, msg.get("shop_id"), data))
        # Shopee hanya butuh 2xx dengan body kosong; balasan lambat atau gagal membuat push dikirim ulang.
        return Response(status_code=204)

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
            return back("tiktok", False, str(e))
        names = [r.name or r.shop_id for r in (ctx.orders.vault.get("tiktok", i) for i in ids) if r] \
            if ctx.orders is not None else ids
        audit(u, "toko TikTok terhubung", ", ".join(names))
        if ctx.orders is not None:
            spawn(ctx.orders.run_once("tiktok"))
        return back("tiktok", True, ", ".join(names))

    @app.post("/tiktok/webhook")
    async def tiktok_webhook(request: Request):
        body = await request.body()
        if ctx.tiktok is None or not ctx.tiktok.verify_webhook(body, request.headers.get("authorization")):
            raise HTTPException(401, "Tanda tangan webhook tidak cocok")
        try:
            msg = json.loads(body or b"{}")
        except ValueError:
            raise HTTPException(400, "Body bukan JSON")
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
        if q:
            like = f"%{q.strip()}%"
            stmt = stmt.where(Order.order_sn.ilike(like) | Order.tracking_number.ilike(like)
                              | Order.buyer_username.ilike(like))
        tz = timezone(timedelta(hours=7))  # tanggal dihitung dalam WIB
        if days:
            start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=int(days) - 1)
            stmt = stmt.where(Order.create_time >= start)
        if date_from:
            stmt = stmt.where(Order.create_time >= datetime.fromisoformat(date_from).replace(tzinfo=tz))
        if date_to:
            stmt = stmt.where(Order.create_time < datetime.fromisoformat(date_to).replace(tzinfo=tz) + timedelta(days=1))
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
               date_to: str | None = None, limit: int = 200):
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

        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["no_pesanan", "platform", "toko", "tanggal", "status", "pembeli", "kode_barang", "produk",
                    "varian", "pcs", "harga", "total_pesanan", "kurir", "resi"])
        with ctx.sm() as s:
            names = shop_names(s)
            stmt = order_query(status, q, platform, shop, days, date_from, date_to)
            for o in s.scalars(stmt.order_by(Order.create_time.desc()).limit(10000)):
                d = order_out(o, names)
                for it in d["items"] or [{}]:
                    w.writerow([d["order_sn"], d["platform"], d["shop_name"] or d["shop_id"], d["create_time"],
                                d["status"], d["buyer"] or "", it.get("sku", ""), it.get("name", ""),
                                it.get("variant", ""), it.get("qty", ""), it.get("price", ""), d["total_amount"],
                                d["carrier"] or "", d["tracking_number"] or ""])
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
                    b = g["buyers"].setdefault(buyer, {"name": buyer, "pcs": 0, "nominal": 0.0, "orders": 0})
                    b["pcs"] += qty
                    b["nominal"] += amount
                    b["orders"] += 1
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
                         "buyers": sorted(g["buyers"].values(), key=lambda b: -b["nominal"]),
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
        errs = [f"{r.name or r.shop_id}: {r.last_error}" for r in ctx.orders.vault.shops() if r.last_error]
        return {"ok": not errs, "changed": n, "errors": errs}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        if user_from(websocket.cookies.get(COOKIE)) is None:
            await websocket.close(code=4401)
            return
        await websocket.accept()
        q = ctx.bus.subscribe()
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=20)
                except asyncio.TimeoutError:
                    ev = {"type": "ping"}
                await websocket.send_json(ev)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            ctx.bus.unsubscribe(q)

    return app
