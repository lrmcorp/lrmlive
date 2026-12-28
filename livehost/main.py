"""Titik masuk CLI.

  python -m livehost.main demo                 # simulasi lengkap tanpa akun/API (dashboard di :8080)
  python -m livehost.main run --title "..."    # live sungguhan (sesi uji, kecuali izin toko utama lengkap)
  python -m livehost.main run --platform tiktok --title "..."  # latihan di dashboard sampai izin TikTok dicatat
  python -m livehost.main sync                 # sinkron basis pengetahuan sekali
  python -m livehost.main style-guide data/transcripts/*.txt
  python -m livehost.main report <session_id>
  python -m livehost.main add-human-session --start ... --end ...
  python -m livehost.main gen-key | hash-password | shopee-auth-url | shopee-auth <code>
  python -m livehost.main reset-password <username>   # lupa password akun dashboard
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .brain.llm import ClaudeLLM, FakeLLM
from .brain.replies import ReplyEngine
from .brain.script import RepetitionGuard, ScriptEngine, build_style_guide
from .config import Settings, load_settings
from .db import make_sessionmaker
from .kb.store import KnowledgeBase
from .kb.sync import KbSyncJob, seed_demo_kb
from .media.speech import ElevenLabsTTS, LiveTalkingAvatar, NullAvatar, NullTTS, PiperTTS, Speaker
from .media.stage import Stage
from .show.orchestrator import EventBus, Orchestrator, pair

log = logging.getLogger("livehost")


def make_llm(s: Settings, override: str | None = None):
    provider = override or s.llm_provider
    return FakeLLM() if provider == "fake" else ClaudeLLM(s.llm_model)


def make_vault(s: Settings, sm):
    """Penyimpanan token toko terenkripsi. Token lama dari file (versi satu toko) dipindah ke database sekali."""
    from .market.vault import ShopVault

    vault = ShopVault(sm, s.token_enc_key)
    vault.import_legacy_file(s.data_dir / "secrets" / "shop_tokens.enc", s.shopee_shop_id)
    return vault


def make_shopee_app(s: Settings, vault):
    from .shopee.client import ShopeeApp

    if not (s.shopee_partner_id and s.shopee_partner_key):
        return None
    return ShopeeApp(s.shopee_partner_id, s.shopee_partner_key, vault, s.shopee_base_url, s.shopee_shop_id,
                     push_key=s.shopee_push_partner_key or "")


def make_tiktok_app(s: Settings, vault):
    from .tiktok.client import TikTokApp

    if not (s.tiktok_app_key and s.tiktok_service_id and s.tiktok_app_secret):
        return None
    return TikTokApp(s.tiktok_app_key, s.tiktok_app_secret, s.tiktok_service_id, vault)


def make_shopee(s: Settings, sm=None):
    """Klien Shopee untuk toko live (aturan 4)."""
    app = make_shopee_app(s, make_vault(s, sm or make_sessionmaker(s.database_url)))
    if app is None:
        raise SystemExit("SHOPEE_PARTNER_ID dan SHOPEE_PARTNER_KEY belum diisi. Lihat deploy/DEPLOY.md.")
    return app


def load_style(s: Settings) -> str:
    p = s.data_dir / "style_guide.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def make_avatar(s: Settings):
    if s.avatar_provider == "livetalking":
        return LiveTalkingAvatar(s.livetalking_url, s.livetalking_session, s.livetalking_control_url)
    return Stage() if s.avatar_provider == "builtin" else NullAvatar()


def build(s: Settings, sm, live, llm, tts, avatar, compositor=None, kb_job=None) -> tuple[Orchestrator, EventBus]:
    kb = KnowledgeBase(sm, s.kb_max_age_sec)
    style = load_style(s)
    guard = RepetitionGuard()
    replies = ReplyEngine(llm, kb, style, effort=s.llm_reply_effort)
    script = ScriptEngine(llm, kb, guard, style, effort=s.llm_script_effort)
    bus = EventBus()
    orch = Orchestrator(s, sm, kb, live, replies, script, Speaker(tts, avatar), guard, bus, compositor, kb_job)
    return orch, bus


async def serve_dashboard(s: Settings, sm, lives: list[Orchestrator], shopee=None, orders=None, tiktok=None) -> None:
    import uvicorn

    from .dashboard.app import Ctx, create_app

    app = create_app(Ctx(s, sm, lives[0].bus, lives[0], shopee, orders, tiktok, lives))
    config = uvicorn.Config(app, host=s.dashboard_host, port=s.dashboard_port, log_level="warning")
    await uvicorn.Server(config).serve()


async def cmd_demo(args) -> None:
    from .dashboard.app import hash_password
    from .shopee.mock import MockLive

    os.environ.setdefault("COOKIE_SECURE", "0")
    s = load_settings()
    s.database_url = f"sqlite:///{s.data_dir}/demo.db"
    if Path(f"{s.data_dir}/demo.db").exists():
        Path(f"{s.data_dir}/demo.db").unlink()
    if not s.admin_password_hash:
        pw = secrets.token_urlsafe(8)
        os.environ["ADMIN_PASSWORD_HASH"] = hash_password(pw)
        print(f"\n  Login dashboard demo: nama pengguna admin, password {pw}\n")
    sm = make_sessionmaker(s.database_url)
    seed_demo_kb(sm)
    shopee = market = tiktok = None
    if args.toko:
        from .market.demo import demo_market, seed_demo

        shopee, tiktok, market = demo_market(sm)
        await seed_demo(sm, market)
    lives = [build(s, sm, live, make_llm(s, args.llm), NullTTS(), Stage(time_scale=s.time_scale))[0]
             for live in (MockLive(comment_rate_per_min=args.rate, time_scale=s.time_scale),
                          *([tiktok_live(s, None)] if args.both else []))]
    pair(lives)
    orch = lives[0]
    bus_printer = asyncio.create_task(_print_events(orch.bus)) if args.verbose else None
    for o in lives:
        await o.start("Demo Host AI", cover_image_url="https://example.invalid/cover.jpg")
    print(f"  Dashboard: http://{s.dashboard_host}:{s.dashboard_port}  (Ctrl+C untuk berhenti)\n")
    tasks = [asyncio.create_task(o.wait()) for o in lives]
    if not args.no_dashboard:
        tasks.append(asyncio.create_task(serve_dashboard(s, sm, lives, shopee, market, tiktok)))
    try:
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=args.minutes * 60 if args.minutes else None)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        pass
    finally:
        for o in lives:
            await o.emergency_stop("demo selesai")
        if bus_printer:
            bus_printer.cancel()
        from .reports import session_report

        print(json.dumps(session_report(sm, orch.session_id)["summary"], indent=2, ensure_ascii=False))


async def _print_events(bus) -> None:
    q = bus.subscribe()
    while True:
        ev = await q.get()
        if ev["type"] in ("comment", "utterance", "escalation"):
            who = ev.get("username", ev.get("kind", ""))
            print(f"[{ev['type']:<10}] {who:<12} {ev.get('text', '')}")


def make_tts(s: Settings):
    if s.tts_provider == "elevenlabs":
        from .media.characters import CHARACTERS, DEFAULT

        if not s.elevenlabs_api_key:
            raise SystemExit("TTS_PROVIDER=elevenlabs, tetapi deploy/secrets/elevenlabs_api_key kosong.")
        backup = PiperTTS(s.piper_bin, s.piper_model) if s.piper_model and Path(s.piper_model).exists() else None
        return ElevenLabsTTS(s.elevenlabs_api_key, s.elevenlabs_model, CHARACTERS[DEFAULT].voice, backup)
    return PiperTTS(s.piper_bin, s.piper_model) if s.tts_provider == "piper" else NullTTS()


def make_video(s: Settings, avatar):
    # Aturan 2: label "AI" hanya ditanam oleh compositor. Tanpa compositor, live sungguhan tidak boleh mulai.
    if not s.compositor_enabled:
        raise SystemExit("COMPOSITOR_ENABLED=1 wajib untuk live: label AI ditanam di video oleh compositor.")
    from .media.compositor import Compositor

    return Compositor(s.avatar_stream_url, s.video_width, s.video_height, s.video_fps, s.video_bitrate,
                      source=avatar if isinstance(avatar, Stage) else None)


def tiktok_live(s: Settings, vault):
    from .tiktok.live import TikTokLive

    shops = vault.shops("tiktok") if vault else []
    return TikTokLive(int(min(shops, key=lambda r: r.id).shop_id) if shops else 0, s.tiktok_stream_url, s.tiktok_stream_key)


def prepare_tiktok(s: Settings, sm, vault, kb_job) -> Orchestrator:
    """Live TikTok. Tanpa TIKTOK_AI_LIVE_APPROVAL_REF: latihan, terlihat di dashboard saja dan tidak ada yang disiarkan."""
    live = tiktok_live(s, vault)
    tts, avatar, compositor = make_tts(s), make_avatar(s), None
    if s.is_rehearsal_tiktok:
        log.warning("LATIHAN TikTok: tidak disiarkan. Setelah TikTok mengizinkan host AI, isi TIKTOK_AI_LIVE_APPROVAL_REF.")
    else:
        if not live.shop_id:
            raise SystemExit("Hubungkan toko TikTok dulu di dashboard, menu Pengaturan.")
        if not (s.tiktok_stream_url and s.tiktok_stream_key):
            raise SystemExit("tiktok_stream_url dan tiktok_stream_key belum diisi (deploy/DEPLOY.md bagian 5).")
        if isinstance(tts, NullTTS):
            raise SystemExit("TTS_PROVIDER belum diisi: live TikTok tidak boleh tanpa suara.")
        compositor = make_video(s, avatar)
    return build(s, sm, live, make_llm(s), tts, avatar, compositor, kb_job)[0]


def prepare_shopee(s: Settings, sm, client, kb_job) -> Orchestrator:
    if s.is_test_live:
        log.warning("Mode SESI UJI (aturan 6). Untuk toko utama isi ALLOW_MAIN_SHOP dan SHOPEE_AI_LIVE_APPROVAL_REF.")
    tts, avatar = make_tts(s), make_avatar(s)
    if isinstance(tts, NullTTS):
        log.warning("TTS_PROVIDER belum diisi: live akan berjalan TANPA SUARA. Isi TTS_PROVIDER=elevenlabs atau piper (deploy/DEPLOY.md bagian 5).")
    return build(s, sm, client, make_llm(s), tts, avatar, make_video(s, avatar), kb_job)[0]


async def start_lives(lives: list[Orchestrator], title: str) -> None:
    """Mulai satu per satu. Kalau satu platform gagal, yang lain tetap live dan alasannya muncul di dashboard."""
    failed = []
    for o in lives:
        try:
            await o.start(title, cover_image_url="-" if o.platform == "tiktok" else "")
        except Exception as e:
            if len(lives) == 1:
                raise
            log.error("Live %s gagal dimulai: %s", o.platform, e)
            failed.append(f"{o.platform}: {e}")
            await o.emergency_stop(f"gagal dimulai: {e}")
    if len(failed) == len(lives):
        raise SystemExit("Tidak ada live yang bisa dimulai. " + " | ".join(failed))


async def cmd_run(args) -> None:
    """Live di Shopee, TikTok, atau keduanya bersamaan dalam satu proses dan satu dashboard."""
    from .market.sync import MarketSync

    s = load_settings()
    on = ("shopee", "tiktok") if args.platform == "both" else (args.platform,)
    if len(on) > 1 and s.avatar_provider != "builtin":
        raise SystemExit("Live di dua platform sekaligus hanya bisa dengan host studio (AVATAR_PROVIDER=builtin).")
    sm = make_sessionmaker(s.database_url)
    vault = make_vault(s, sm) if s.token_enc_key else None
    if "shopee" in on:
        shopee = make_shopee(s, sm)
        vault = shopee.vault
    else:
        shopee = make_shopee_app(s, vault) if vault else None
    tiktok = make_tiktok_app(s, vault) if vault else None
    client = shopee.live_client() if shopee else None  # katalog dari Shopee, ERP, atau kb_manual.json
    kb_job = KbSyncJob(sm, s, client)
    await kb_job.run_once()
    if kb_job.last_error and not (on == ("tiktok",) and s.is_rehearsal_tiktok):
        raise SystemExit(f"Sinkron KB gagal, live tidak dimulai: {kb_job.last_error}")
    # Semua diperiksa dulu sebelum ada yang dimulai: kunci yang kosong tidak boleh ketahuan setelah satu live tayang.
    lives = [prepare_shopee(s, sm, client, kb_job) if p == "shopee" else prepare_tiktok(s, sm, vault, kb_job) for p in on]
    pair(lives)
    market = MarketSync(sm, vault, shopee, tiktok, s.order_sync_interval) if (shopee or tiktok) else None
    try:
        await start_lives(lives, args.title)
        # Dashboard selama live sama lengkapnya dengan mode siaga: toko, pesanan, dan push tetap jalan.
        jobs = [*(o.wait() for o in lives), kb_job.run_forever(), serve_dashboard(s, sm, lives, shopee, market, tiktok)]
        await asyncio.gather(*jobs, *([market.run_forever()] if market else []))
    finally:
        await asyncio.gather(*(o.emergency_stop("proses dihentikan") for o in lives))
        for app in (shopee, tiktok):
            if app:
                await app.aclose()


async def cmd_serve(args) -> None:
    """Mode siaga untuk server: dashboard, sinkron KB, dan sinkron pesanan semua toko jalan; live belum dimulai."""
    from .market.sync import MarketSync

    s = load_settings()
    sm = make_sessionmaker(s.database_url)
    vault = make_vault(s, sm) if s.token_enc_key else None
    shopee = make_shopee_app(s, vault) if vault else None
    tiktok = make_tiktok_app(s, vault) if vault else None
    client = shopee.live_client() if shopee else None
    kb_job = KbSyncJob(sm, s, client)
    market = MarketSync(sm, vault, shopee, tiktok, s.order_sync_interval) if (shopee or tiktok) else None
    lives = [build(s, sm, client, make_llm(s), NullTTS(), make_avatar(s), None, kb_job)[0]]
    if s.avatar_provider == "builtin":  # host dan mode chat TikTok bisa diatur sebelum live
        lives.append(build(s, sm, tiktok_live(s, vault), make_llm(s), NullTTS(), make_avatar(s), None, kb_job)[0])
        pair(lives)
    tasks = [asyncio.create_task(serve_dashboard(s, sm, lives, shopee, market, tiktok))]
    if client:
        tasks.append(asyncio.create_task(kb_job.run_forever()))
    else:
        log.warning("Shopee belum dikonfigurasi (partner_id, partner_key, TOKEN_ENC_KEY). Lihat deploy/DEPLOY.md.")
    if market:
        tasks += [asyncio.create_task(market.run_forever()), asyncio.create_task(market.extras.run_forever())]
    if tiktok is None:
        log.info("TikTok Shop belum dikonfigurasi (TIKTOK_APP_KEY, TIKTOK_SERVICE_ID, app_secret).")
    log.info("Mode siaga: dashboard aktif, live belum dimulai.")
    try:
        await asyncio.gather(*tasks)
    finally:
        for app in (shopee, tiktok):
            if app:
                await app.aclose()


async def cmd_sync(args) -> None:
    s = load_settings()
    sm = make_sessionmaker(s.database_url)
    client = make_shopee(s, sm).live_client() if s.shopee_partner_id else None
    job = KbSyncJob(sm, s, client)
    await job.run_once()
    if job.last_error:
        raise SystemExit(f"GAGAL: {job.last_error}")
    print("OK")


async def cmd_style(args) -> None:
    s = load_settings()
    texts = [Path(p).read_text(encoding="utf-8") for p in args.files]
    guide = await build_style_guide(make_llm(s), texts)
    out = s.data_dir / "style_guide.md"
    out.write_text(guide, encoding="utf-8")
    print(f"Panduan gaya ditulis ke {out}. Periksa dan sunting sebelum dipakai.")


def cmd_report(args) -> None:
    from .reports import session_report

    s = load_settings()
    print(json.dumps(session_report(make_sessionmaker(s.database_url), args.session_id), indent=2, ensure_ascii=False))


def cmd_add_human(args) -> None:
    from .reports import add_human_session

    s = load_settings()
    metrics = json.loads(args.metrics) if args.metrics else {}
    sm = make_sessionmaker(s.database_url)
    shop_id = s.shopee_shop_id
    if not shop_id and s.token_enc_key:  # sama dengan toko live: toko Shopee pertama yang terhubung
        shops = make_vault(s, sm).shops("shopee")
        shop_id = int(min(shops, key=lambda r: r.id).shop_id) if shops else 0
    if not shop_id:
        raise SystemExit("Toko live belum diketahui: isi SHOPEE_SHOP_ID atau hubungkan toko dulu.")

    def when(v: str) -> datetime:
        dt = datetime.fromisoformat(v)
        dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone(timedelta(hours=7)))  # tanpa zona berarti WIB
        return dt.astimezone(timezone.utc)

    start, end = when(args.start), when(args.end)
    if end <= start:
        raise SystemExit("Waktu selesai harus setelah waktu mulai.")
    sid = add_human_session(sm, shop_id, start, end, metrics=metrics)
    print(f"Sesi manusia tercatat: {sid}")


def cmd_reset_password(args) -> None:
    from sqlalchemy import select

    from .dashboard.app import hash_password
    from .db import AdminUser, AuditLog

    sm = make_sessionmaker(load_settings().database_url)
    with sm() as s:
        u = s.scalars(select(AdminUser).where(AdminUser.username == args.username.strip().lower())).first()
        if u is None:
            names = ", ".join(s.scalars(select(AdminUser.username))) or "belum ada"
            sys.exit(f"Akun {args.username} tidak ada. Akun yang ada: {names}")
        pw = getpass.getpass(f"Password baru untuk {u.username}: ")
        if len(pw) < 10:
            sys.exit("Minimal 10 karakter")
        if getpass.getpass("Ulangi: ") != pw:
            sys.exit("Password tidak sama")
        u.password_hash = hash_password(pw)
        u.pw_version += 1
        u.active = True
        s.add(AuditLog(username="server", action="reset password", detail=f"{u.username} lewat terminal"))
        s.commit()
    print(f"Password {u.username} diganti dan akunnya aktif. Login lama akun ini sudah keluar.")


async def cmd_auth_url(args) -> None:
    s = load_settings()
    print(make_shopee(s).auth_url(s.shopee_redirect_url))


async def cmd_auth(args) -> None:
    s = load_settings()
    app = make_shopee(s)
    shops = await app.connect(args.code, args.shop_id or s.shopee_shop_id, by="terminal")
    await app.aclose()
    print(f"Token toko {', '.join(map(str, shops))} tersimpan terenkripsi.")


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx mencatat URL lengkap, termasuk access_token, sign, dan app_secret di query: jangan masuk log.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    p = argparse.ArgumentParser(prog="livehost")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo", help="simulasi lengkap tanpa akun")
    d.add_argument("--minutes", type=float, default=0)
    d.add_argument("--rate", type=float, default=12, help="komentar per menit")
    d.add_argument("--llm", choices=["fake", "claude"], default="fake")
    d.add_argument("--both", action="store_true", help="tambah live TikTok (latihan) yang berjalan bersamaan")
    d.add_argument("--toko", action="store_true", help="isi toko contoh (Shopee dan TikTok tiruan) untuk halaman pesanan, performa, dan laba")
    d.add_argument("--no-dashboard", action="store_true")
    d.add_argument("-v", "--verbose", action="store_true")
    r = sub.add_parser("run", help="live sungguhan")
    r.add_argument("--title", required=True)
    r.add_argument("--platform", choices=["shopee", "tiktok", "both"], default="shopee",
                   help="both: Shopee dan TikTok bersamaan, host berbeda")
    sub.add_parser("serve", help="mode siaga: dashboard tanpa memulai live")
    sub.add_parser("sync")
    st = sub.add_parser("style-guide")
    st.add_argument("files", nargs="+")
    rp = sub.add_parser("report")
    rp.add_argument("session_id", type=int)
    h = sub.add_parser("add-human-session")
    h.add_argument("--start", required=True)
    h.add_argument("--end", required=True)
    h.add_argument("--metrics", help='JSON, mis. {"gmv": 1500000, "viewers": 320}')
    sub.add_parser("gen-key")
    sub.add_parser("hash-password")
    rpw = sub.add_parser("reset-password", help="ganti password akun dashboard tanpa login, mis. saat lupa")
    rpw.add_argument("username")
    sub.add_parser("shopee-auth-url")
    a = sub.add_parser("shopee-auth")
    a.add_argument("code")
    a.add_argument("--shop-id", type=int, default=0, help="shop_id dari alamat callback (default SHOPEE_SHOP_ID)")
    args = p.parse_args(argv)

    if args.cmd == "gen-key":
        from cryptography.fernet import Fernet

        print(Fernet.generate_key().decode())
    elif args.cmd == "hash-password":
        from .dashboard.app import hash_password

        pw = getpass.getpass("Password admin baru: ")
        if len(pw) < 10:
            sys.exit("Minimal 10 karakter")
        print(hash_password(pw))
    elif args.cmd == "reset-password":
        cmd_reset_password(args)
    elif args.cmd == "report":
        cmd_report(args)
    elif args.cmd == "add-human-session":
        cmd_add_human(args)
    else:
        fn = {"demo": cmd_demo, "run": cmd_run, "serve": cmd_serve, "sync": cmd_sync, "style-guide": cmd_style,
              "shopee-auth-url": cmd_auth_url, "shopee-auth": cmd_auth}[args.cmd]
        try:
            asyncio.run(fn(args))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
