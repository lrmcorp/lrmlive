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

from ..db import Comment, LiveSession, Order, PushEvent, Utterance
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
    return hmac.compare_digest(sig, good) and int(exp) > time.time()


@dataclass
class Ctx:
    settings: object
    sm: object
    bus: object
    orchestrator: object | None = None
    shopee: object | None = None  # ShopeeClient, None kalau partner_id/partner_key belum diisi
    orders: object | None = None  # OrderSyncJob


class LoginIn(BaseModel):
    password: str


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
    # Password yang diganti dari dashboard disimpan di volume data dan menimpa secret admin_password_hash.
    pw_file = Path(ctx.settings.data_dir) / "secrets" / "admin_password_hash"
    pw = {"hash": pw_file.read_text().strip() if pw_file.exists() else ctx.settings.admin_password_hash}
    pw_hash = pw["hash"]
    if not pw_hash:
        raise RuntimeError("ADMIN_PASSWORD_HASH belum di-set. Buat dengan: python -m livehost.main hash-password")

    def session_key() -> str:
        # Kunci sesi ikut berubah saat password diganti, jadi semua login lama otomatis keluar.
        return secret + "|" + pw["hash"][-16:]

    def set_session(response: Response) -> None:
        response.set_cookie(COOKIE, make_token(session_key()), httponly=True, samesite="strict",
                            secure=os.environ.get("COOKIE_SECURE", "1") == "1")

    def auth(request: Request) -> None:
        if not check_token(session_key(), request.cookies.get(COOKIE)):
            raise HTTPException(401, "Belum login")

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
        if not verify_password(body.password, pw["hash"]):
            time.sleep(1)
            raise HTTPException(401, "Password salah")
        set_session(response)
        return {"ok": True}

    @app.post("/api/password", dependencies=[Depends(auth)])
    def change_password(body: PasswordIn, response: Response):
        if not verify_password(body.current, pw["hash"]):
            time.sleep(1)
            raise HTTPException(400, "Password lama salah")
        if len(body.new) < 10:
            raise HTTPException(400, "Password baru minimal 10 karakter")
        if body.new == body.current:
            raise HTTPException(400, "Password baru harus berbeda dari yang lama")
        new_hash = hash_password(body.new)
        pw_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = pw_file.with_suffix(".tmp")
        tmp.write_text(new_hash)
        tmp.chmod(0o600)
        tmp.replace(pw_file)
        pw["hash"] = new_hash
        set_session(response)  # login yang dipakai sekarang tetap jalan, yang lain keluar
        return {"ok": True}

    @app.get("/api/me")
    def me(request: Request):
        # Tanpa auth: halaman memakai ini untuk memilih layar login tanpa memicu error 401 di konsol.
        return {"logged_in": check_token(session_key(), request.cookies.get(COOKIE))}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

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

    @app.post("/api/say", dependencies=[Depends(auth)])
    def say(body: SayIn):
        text = body.text.strip()
        if not text:
            raise HTTPException(400, "Teks kosong")
        orch().say_manual(text, body.comment_id)
        return {"ok": True}

    @app.post("/api/comments/{cid}/ignore", dependencies=[Depends(auth)])
    def ignore(cid: int):
        orch().ignore_comment(cid)
        return {"ok": True}

    @app.post("/api/ban", dependencies=[Depends(auth)])
    async def ban(body: BanIn):
        await orch().ban_user(body.user_id)
        return {"ok": True}

    @app.post("/api/pause", dependencies=[Depends(auth)])
    def pause():
        orch().pause()
        return {"ok": True}

    @app.post("/api/resume", dependencies=[Depends(auth)])
    def resume():
        orch().resume()
        return {"ok": True}

    @app.post("/api/emergency-stop", dependencies=[Depends(auth)])
    async def stop(body: StopIn):
        await orch().emergency_stop(body.reason or "tombol stop darurat")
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

    @app.get("/shopee/connect", dependencies=[Depends(auth)])
    def shopee_connect():
        # state ikut di redirect URL dan dicek di callback, karena cookie login (SameSite=Strict)
        # tidak terkirim saat Shopee mengalihkan browser kembali ke sini.
        # Kunci berbeda dari cookie login, supaya state yang ikut terkirim ke Shopee tidak bisa dipakai sebagai sesi.
        state = make_token(state_secret, ttl=900)
        redirect = f"{ctx.settings.shopee_redirect_url}?state={state}"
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
            return RedirectResponse(f"/?shopee=gagal&pesan={quote(str(e)[:200])}#toko", status_code=303)
        if ctx.orders is not None:
            spawn(ctx.orders.run_once())
        return RedirectResponse("/?shopee=terhubung#toko", status_code=303)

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
        if not check_token(session_key(), websocket.cookies.get(COOKIE)):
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
