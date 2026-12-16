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
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select

from ..db import AdminUser, AuditLog, Comment, LiveSession, Order, PushEvent, Utterance, utcnow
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
    shopee: object | None = None  # ShopeeClient, None kalau partner_id/partner_key belum diisi
    orders: object | None = None  # OrderSyncJob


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

    # Toko Shopee: hubungkan toko, callback otorisasi, notifikasi push, dan pesanan.
    state_secret = secret + "|shopee-oauth-state"
    background: set[asyncio.Task] = set()

    def spawn(coro) -> None:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)

    def shopee():
        if ctx.shopee is None:
            raise HTTPException(409, "Shopee belum dikonfigurasi di server (SHOPEE_PARTNER_ID dan partner_key).")
        return ctx.shopee

    @app.get("/api/shopee/status", dependencies=[Depends(auth)])
    def shopee_status():
        st = ctx.settings
        out = {"configured": ctx.shopee is not None, "connected": False, "shop_id": None, "token_expires_at": None,
               "partner_id": st.shopee_partner_id or None, "sandbox": "test-stable" in st.shopee_base_url,
               "redirect_url": st.shopee_redirect_url, "push_url": st.shopee_push_url, "orders": None}
        if ctx.shopee is not None:
            t = ctx.shopee.tokens.load()
            if t:
                out.update(connected=True, shop_id=ctx.shopee.shop_id,
                           token_expires_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t.expire_at)))
        if ctx.orders is not None:
            out["orders"] = ctx.orders.status()
        with ctx.sm() as s:
            last = s.scalars(select(PushEvent).order_by(PushEvent.id.desc()).limit(1)).first()
            out["last_push"] = {"code": last.code, "at": last.received_at.isoformat()} if last else None
        return out

    @app.get("/shopee/connect")
    def shopee_connect(me: AdminUser = Depends(owner)):
        # state ikut di redirect URL dan dicek di callback, karena cookie login (SameSite=Strict)
        # tidak terkirim saat Shopee mengalihkan browser kembali ke sini.
        # Kunci berbeda dari cookie login, supaya state yang ikut terkirim ke Shopee tidak bisa dipakai sebagai sesi.
        state = make_token(state_secret, ttl=900)
        redirect = f"{ctx.settings.shopee_redirect_url}?state={state}"
        audit(me, "hubungkan toko Shopee")
        return RedirectResponse(shopee().auth_url(redirect), status_code=303)

    @app.get("/shopee/callback")
    async def shopee_callback(state: str = "", code: str = "", shop_id: int = 0):
        if not check_token(state_secret, state):
            raise HTTPException(400, "Tautan otorisasi tidak valid atau sudah lewat 15 menit. Ulangi dari dashboard.")
        if not code or not shop_id:
            raise HTTPException(400, "Shopee tidak mengirim code atau shop_id. Pastikan yang login adalah akun toko.")
        try:
            await shopee().exchange_code(code, shop_id)
        except Exception as e:  # noqa: BLE001
            return RedirectResponse(f"/?shopee=gagal&pesan={quote(str(e)[:200])}#pesanan", status_code=303)
        if ctx.orders is not None:
            spawn(ctx.orders.run_once())
        return RedirectResponse("/?shopee=terhubung#pesanan", status_code=303)

    @app.post("/shopee/push")
    async def shopee_push(request: Request):
        body = await request.body()
        client = ctx.shopee
        if client is None or not client.verify_push(ctx.settings.shopee_push_url, body,
                                                    request.headers.get("authorization")):
            raise HTTPException(401, "Tanda tangan push tidak cocok")
        try:
            msg = json.loads(body or b"{}")
        except ValueError:
            raise HTTPException(400, "Body bukan JSON")
        code = int(msg.get("code") or 0)
        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
        with ctx.sm() as s:
            ev = PushEvent(code=code, shop_id=msg.get("shop_id"), data=data)
            s.add(ev)
            s.commit()
            eid = ev.id
        if ctx.orders is not None:
            spawn(ctx.orders.handle_push(eid, code, data))
        # Shopee hanya butuh 2xx dengan body kosong; balasan lambat atau gagal membuat push dikirim ulang.
        return Response(status_code=204)

    @app.get("/api/orders", dependencies=[Depends(auth)])
    def orders(status: str | None = None, q: str | None = None, limit: int = 200):
        with ctx.sm() as s:
            stmt = select(Order)
            if status:
                stmt = stmt.where(Order.status.in_(status.split(",")))
            if q:
                like = f"%{q.strip()}%"
                stmt = stmt.where(Order.order_sn.ilike(like) | Order.tracking_number.ilike(like)
                                  | Order.buyer_username.ilike(like))
            rows = s.scalars(stmt.order_by(Order.create_time.desc()).limit(min(limit, 500)))
            return [{"order_sn": o.order_sn, "status": o.status, "create_time": o.create_time.isoformat(),
                     "update_time": o.update_time.isoformat() if o.update_time else None,
                     "ship_by_date": o.ship_by_date.isoformat() if o.ship_by_date else None,
                     "total_amount": o.total_amount, "currency": o.currency, "cod": o.cod,
                     "buyer": o.buyer_username, "carrier": o.shipping_carrier, "tracking_number": o.tracking_number,
                     "items": o.items or []} for o in rows]

    @app.post("/api/orders/sync", dependencies=[Depends(auth)])
    async def orders_sync():
        if ctx.orders is None:
            shopee()
            raise HTTPException(409, "Sinkron pesanan belum aktif")
        n = await ctx.orders.run_once()
        if ctx.orders.last_error:
            raise HTTPException(502, ctx.orders.last_error)
        return {"ok": True, "changed": n}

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
