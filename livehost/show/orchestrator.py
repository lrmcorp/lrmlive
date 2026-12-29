"""Pengatur alur live (brief komponen 4).

Prioritas ucapan (tertinggi dulu):
  1. manual admin (ambil alih dari dashboard)
  2. balasan komentar (bisa memotong naskah yang sedang diucapkan)
  3. tanggapan spontan dan sapaan penonton baru (dengan jeda minimum)
  4. pengumuman voucher / ajakan beli (terjadwal)
  5. naskah produk (rotasi produk, sisipan klip demo, jeda)
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field, replace
from types import SimpleNamespace

from sqlalchemy import select

from ..brain import manners
from ..brain.topics import BRIDGES, filler
from ..brain.replies import REACTIONS, ReplyEngine, ReplyResult, escalation_line
from ..brain.script import RepetitionGuard, ScriptEngine, ScriptLine
from ..brain.triage import mood, triage
from ..db import AppSetting, AvatarBinding, Comment, DemoStep, HostShop, LiveSession, SessionMetric, Utterance, utcnow
from ..kb.store import KnowledgeBase
from ..media.characters import CHARACTERS, DEFAULT_STUDIO, MAX_CAST, STUDIOS, persona

log = logging.getLogger(__name__)

PRIO_MANUAL, PRIO_REPLY, PRIO_GREET, PRIO_PROMO, PRIO_SCRIPT = 0, 1, 2, 3, 4
INTERRUPTIBLE = {"script", "topic", "cta", "voucher", "greet"}  # hanya teks ketikan admin yang boleh memotong
REFILL_BELOW = 3  # naskah berikutnya mulai ditulis selagi masih ada sebanyak ini, supaya host tidak pernah diam
REPLY_MAX_AGE_SEC = 45  # komentar lebih lama dari ini tidak dijawab lisan (ditandai terlewat)
REACTION_MAX_AGE_SEC = 20  # lelucon yang sudah lewat tidak ditanggapi lagi
DUPLICATE_WINDOW_SEC = 60  # pertanyaan identik dalam jendela ini tidak dijawab ulang


ONE_WAY_PROMPT = ("\nMODE SATU ARAH: komentar tidak dijawab di live ini. Jangan mengajak penonton bertanya atau menulis komentar, "
                  "dan jangan menjanjikan jawaban. Arahkan ke halaman produk untuk detailnya.\n")


TIKTOK_PROMPT = ("\nLIVE INI DI TIKTOK: jangan menyebut Shopee. Ongkir, voucher, promo, dan kebijakan yang di FAKTA tertulis "
                 "untuk Shopee tidak berlaku di sini; kalau ditanya soal itu, set needs_admin=true.\n")


class RuleViolation(RuntimeError):
    pass


from ..textutil import err_text, spoken_name  # noqa: E402  (dipakai juga oleh mesin balas komentar)


def ensure_avatar_binding(sm, avatar_id: str, shop_id: int) -> None:
    """Aturan 4: satu avatar hanya untuk satu akun toko, dan sebaliknya."""
    with sm() as s:
        by_avatar = s.get(AvatarBinding, avatar_id)
        by_shop = s.scalars(select(AvatarBinding).where(AvatarBinding.shop_id == shop_id)).first()
        if by_avatar and by_avatar.shop_id != shop_id:
            raise RuleViolation(f"Avatar {avatar_id} sudah terikat ke toko {by_avatar.shop_id}")
        if by_shop and by_shop.avatar_id != avatar_id:
            raise RuleViolation(f"Toko {shop_id} sudah memakai avatar {by_shop.avatar_id}")
        if not by_avatar:
            s.add(AvatarBinding(avatar_id=avatar_id, shop_id=shop_id))
            s.commit()


def choose_avatar(sm, avatar_id: str, shop_id: int) -> None:
    """Pemilik mengganti host mesin GPU. Aturan 4 tetap: karakter milik toko lain ditolak, dan toko hanya punya satu."""
    with sm() as s:
        taken = s.get(AvatarBinding, avatar_id)
        if taken:
            if taken.shop_id != shop_id:
                raise RuleViolation(f"Karakter ini sudah dipakai toko {taken.shop_id}. Satu karakter hanya untuk satu toko.")
            return
        for old in s.scalars(select(AvatarBinding).where(AvatarBinding.shop_id == shop_id)):
            s.delete(old)
        s.flush()  # hapus dulu, baru tambah: shop_id unik
        s.add(AvatarBinding(avatar_id=avatar_id, shop_id=shop_id))
        s.commit()


def claim_hosts(sm, ids, shop_id: int) -> None:
    """Aturan 4: host milik toko lain ditolak."""
    with sm() as s:
        for cid in ids:
            row = s.get(HostShop, cid)
            if row is None:
                s.add(HostShop(host_id=cid, shop_id=shop_id))
            elif row.shop_id != shop_id:
                raise RuleViolation(f"{CHARACTERS[cid].name} sudah dipakai toko {row.shop_id}. Satu host hanya untuk satu toko.")
        s.commit()


@dataclass
class CastPlan:
    """Siapa yang live. auto: tiap live host yang paling lama tidak tampil; manual: pilihan pemilik."""

    auto: bool = True
    size: int = 1
    ids: list[str] = field(default_factory=list)
    studio: str = DEFAULT_STUDIO

    @classmethod
    def load(cls, sm, key: str = "cast") -> "CastPlan":
        with sm() as s:
            row, base = s.get(AppSetting, key), s.get(AppSetting, "cast")
        p = cls(**json.loads((row or base).value)) if row or base else cls()
        p.auto = p.auto or row is None  # pilihan host milik live lain tidak ditiru: satu host hanya untuk satu toko
        p.ids = [i for i in p.ids if i in CHARACTERS][:MAX_CAST]
        p.studio = p.studio if p.studio in STUDIOS else DEFAULT_STUDIO
        p.auto = p.auto or not p.ids
        return p

    def pick(self, sm, shop_id: int, avoid=(), clash=()) -> list[str]:
        """`avoid`: host live lain, dilewati pilihan otomatis. `clash`: yang juga tidak boleh dipilih sendiri."""
        if not self.auto:
            both = [CHARACTERS[i].name for i in self.ids if i in clash]
            if both:
                raise RuleViolation(f"{' dan '.join(both)} dipakai live yang lain. Pilih host yang berbeda.")
            return self.ids
        with sm() as s:
            row = s.get(AppSetting, "cast_history")
            owners = {h.host_id: h.shop_id for h in s.scalars(select(HostShop)) if h.host_id in CHARACTERS} if shop_id else {}
        taken = {c for c, shop in owners.items() if shop != shop_id} | set(avoid)
        mine = [c for c, shop in owners.items() if shop == shop_id]
        # Setengah host disisakan untuk toko lain. Tanpa ini, pergantian otomatis di Shopee lama-lama memiliki
        # semua host, dan live TikTok yang berjalan bersamaan tidak kebagian.
        pool = mine if len(mine) >= len(CHARACTERS) // 2 else CHARACTERS
        used = row.value.split(",") if row else []  # yang terakhir tampil ada di belakang
        free = [c for c in CHARACTERS if c in pool and c not in taken]
        if not free:
            raise RuleViolation("Semua host sudah dipakai toko lain. Satu host hanya untuk satu toko.")
        return sorted(free, key=lambda c: used.index(c) if c in used else -1)[:self.size]


def remember_cast(sm, ids) -> None:
    with sm() as s:
        row = s.get(AppSetting, "cast_history")
        used = [c for c in (row.value.split(",") if row else []) if c in CHARACTERS and c not in ids]
        s.merge(AppSetting(key="cast_history", value=",".join([*used, *ids]), updated_at=utcnow()))
        s.commit()


def binding_id(host_id: str) -> str:
    return f"nyata:{host_id}"[:64]


class EventBus:
    def __init__(self):
        self.subs: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subs.discard(q)

    def publish(self, event: dict) -> None:
        event.setdefault("ts", time.time())
        for q in list(self.subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass


@dataclass(order=True)
class Spoken:
    priority: int
    seq: int
    kind: str = field(compare=False)
    text: str = field(compare=False)
    fact_ids: list[str] = field(default_factory=list, compare=False)
    item_id: int | None = field(default=None, compare=False)
    comment_id: int | None = field(default=None, compare=False)
    received_mono: float | None = field(default=None, compare=False)
    started: bool = field(default=False, compare=False)
    media: str | None = field(default=None, compare=False)  # foto atau video demo
    asked: dict | None = field(default=None, compare=False)  # komentar yang dijawab: username dan text


def pair(orchs: list["Orchestrator"]) -> None:
    """Beberapa live dalam satu proses. Masing-masing punya host, suara, antrean, dan tombol stop sendiri."""
    for i, o in enumerate(orchs):
        if o.stage is None:
            continue
        o.peers = [p for p in orchs if p is not o and p.stage is not None]
        if i and o.plan.auto:
            try:
                o._apply_cast(o.choose(o.plan))
            except RuleViolation:  # ditolak saat live dimulai; dashboard tetap jalan
                pass


class Orchestrator:
    def __init__(self, settings, sm, kb: KnowledgeBase, live, replies: ReplyEngine, script: ScriptEngine,
                 speaker, guard: RepetitionGuard, bus: EventBus, compositor=None, kb_job=None,
                 clock=time.monotonic):
        self.s, self.sm, self.kb, self.live = settings, sm, kb, live
        self.replies, self.script, self.speaker, self.guard = replies, script, speaker, guard
        self.bus, self.compositor, self.kb_job, self.clock = bus, compositor, kb_job, clock
        self.seq = itertools.count()
        self.queue: asyncio.PriorityQueue[Spoken] = asyncio.PriorityQueue()
        self.script_lines: deque[ScriptLine] = deque()
        script.pending = lambda: [x.text for x in self.script_lines]
        self.session_id: int | None = None
        self.shopee_session_id: int | None = None
        self.focus_item_id: int | None = None
        self._planned: int | None = None  # produk terakhir yang naskahnya ditulis
        self.running = False
        self.paused = False
        self.stop_reason: str | None = None
        self.focus_name = ""
        self._thinking: dict[int, dict] = {}  # komentar yang sedang dicarikan jawaban
        self._writing: str | None = None  # bagian naskah yang sedang ditulis
        self._speaking: dict | None = None
        self._turn = 0  # giliran bicara saat live berdua
        self.cast: list[str] = []
        # Host studio hanya ada kalau avatarnya Stage; LiveTalking memakai avatar yang dipasang di sana.
        self.stage = speaker.avatar if hasattr(speaker.avatar, "set_cast") else None
        self.peers: list[Orchestrator] = []  # live lain yang berjalan bersamaan (lihat `pair`)
        self._style_base = (replies.system, script.system)
        self._persona = ""
        self._manners = manners.BASELINE
        with sm() as s:
            row = s.get(AppSetting, self._key("chat_reply")) or s.get(AppSetting, "chat_reply")
        self.chat_reply = row is None or row.value == "1"  # False: satu arah, chat dicatat tapi tidak dijawab
        self._set_prompts()
        self.gpu = speaker.avatar if hasattr(speaker.avatar, "hosts") else None
        self.host: dict | None = None  # host realistis yang dipilih: id, name, gender, origin, look
        if self.stage is not None:
            self.plan = CastPlan.load(sm, self._key("cast"))
            try:
                self._apply_cast(self.plan.pick(sm, self.shop_id))
            except RuleViolation:  # semua host milik toko lain: live ditolak saat dimulai, dashboard tetap jalan
                self._apply_cast(list(CHARACTERS)[:1])
        elif self.gpu is not None:
            with sm() as s:
                row = s.get(AppSetting, "real_host")
            if row:
                self._apply_host(json.loads(row.value))
        self._tasks: list[asyncio.Task] = []
        self._answers: set[asyncio.Task] = set()  # disimpan supaya tugas yang berjalan tidak dibuang garbage collector
        self._refill: asyncio.Task | None = None
        self._refill_at = 0.0
        self._current: asyncio.Task | None = None
        self._current_kind: str | None = None
        self._product_cycle = None
        self._greet_names: list[str] = []
        self._reaction: tuple[str, str, float] | None = None  # (suasana, nama, waktu) yang belum ditanggapi
        self._last_reaction = -1e9
        self._last_line = ""
        self._greeted: set[str] = set()
        self._answer_sem = asyncio.Semaphore(4)
        self._seen_keys: set[str] = set()
        self._recent_questions: dict[str, float] = {}
        self._rotations = 0
        now = clock()
        self._last_cta = now
        self._last_voucher = now - settings.voucher_every_sec * 0.8
        self._last_greet = 0.0
        self.stats = {"comments": 0, "answered": 0, "escalated": 0, "skipped": 0, "interrupted": 0}

    @property
    def is_test(self) -> bool:
        return self.s.is_rehearsal_tiktok if self.platform == "tiktok" else self.s.is_test_live

    @property
    def platform(self) -> str:
        return getattr(self.live, "platform", "shopee")

    def _key(self, name: str) -> str:
        """Pengaturan per platform, supaya host dan mode chat TikTok dan Shopee bisa berbeda."""
        return name if self.platform == "shopee" else f"{name}:{self.platform}"

    def choose(self, plan: CastPlan) -> list[str]:
        """Host untuk rencana ini, tidak pernah sama dengan host live lain yang berjalan bersamaan."""
        fixed = {c for p in self.peers if p.running or not p.plan.auto for c in p.cast}
        return plan.pick(self.sm, self.shop_id, {c for p in self.peers for c in p.cast}, fixed)

    @property
    def shop_id(self) -> int:
        if self.platform == "tiktok":
            return self.live.shop_id
        return int(self.s.shopee_shop_id or getattr(self.live, "shop_id", 0) or 0)

    def voice_file(self, cid: str):
        """Suara khusus karakter kalau dipasang: data/voices/<id>.onnx. None berarti memakai suara bawaan."""
        p = self.s.data_dir / "voices" / f"{cid}.onnx"
        return p if p.exists() else None

    def own_voice(self, cid: str) -> bool:
        return hasattr(self.speaker.tts, "host_voice") or self.voice_file(cid) is not None

    def _voice(self, host) -> tuple[str | None, float]:
        """(suara, tinggi suara) host: suara sendiri kalau ada, kalau tidak suara bawaan dengan tinggi berbeda."""
        if hasattr(self.speaker.tts, "host_voice"):
            return self.speaker.tts.host_voice(host), 1.0
        v = self.voice_file(host.id)
        return (str(v), 1.0) if v else (None, getattr(host, "pitch", 1.0))

    def _set_prompts(self) -> None:
        reply, script = self._style_base
        extra = self._persona + self._manners + (TIKTOK_PROMPT if self.platform == "tiktok" else "")
        self.replies.system = reply + extra
        self.script.system = script + extra + ("" if self.chat_reply else ONE_WAY_PROMPT)

    def set_chat_reply(self, on: bool) -> None:
        """Balas chat atau satu arah. Berlaku langsung, juga saat live, dan diingat setelah restart."""
        with self.sm() as s:
            s.merge(AppSetting(key=self._key("chat_reply"), value="1" if on else "0", updated_at=utcnow()))
            s.commit()
        self.chat_reply = on
        self._set_prompts()
        if not on:  # sapaan dan tanggapan yang menunggu ikut batal; jawaban yang mengantre dibuang saat gilirannya
            self._reaction, self._greet_names = None, []
        self.bus.publish({"type": "chat_mode", "chat_reply": on})

    def _apply_cast(self, ids) -> None:
        self.cast = list(ids)
        hosts = [CHARACTERS[c] for c in ids]
        self.stage.set_cast(ids, self.plan.studio)
        self._persona = persona(hosts)
        self._set_prompts()
        for c in hosts:
            self.speaker.voices[c.id] = self._voice(c)

    def set_cast(self, plan: CastPlan) -> None:
        """Atur host dan studio. Berlaku langsung, juga saat live, dan diingat setelah restart."""
        if self.stage is None:
            raise RuleViolation("Host studio tidak dipakai di server ini.")
        # Saat live dengan pilihan otomatis, host yang sedang tampil tetap; pergantian terjadi di live berikutnya.
        keep = self.running and plan.auto and len(self.cast) == plan.size
        ids = self.cast if keep else self.choose(plan)
        if self.shop_id and (self.running or not plan.auto):
            claim_hosts(self.sm, ids, self.shop_id)
        value = json.dumps({"auto": plan.auto, "size": plan.size, "ids": plan.ids, "studio": plan.studio})
        with self.sm() as s:
            s.merge(AppSetting(key=self._key("cast"), value=value, updated_at=utcnow()))
            s.commit()
        self.plan = plan
        self._apply_cast(ids)
        if self.running:
            remember_cast(self.sm, ids)
        for p in self.peers:  # live lain yang menunggu giliran dan memilih otomatis mengalah
            if not p.running and p.plan.auto and set(p.cast) & set(ids):
                p._apply_cast(p.choose(p.plan))
        self.bus.publish({"type": "character"})

    def _coming_host(self):
        """Host yang akan mengucapkan kalimat berikutnya, supaya tanggapan spontan memakai gayanya sendiri."""
        if self.cast:
            return CHARACTERS[self.cast[self._turn % len(self.cast)]]
        return CHARACTERS.get((self.host or {}).get("id"))

    def _next_speaker(self) -> str | None:
        """Live berdua: tiap kalimat berganti orang."""
        if not self.cast:
            return None
        self._turn += 1
        return self.cast[(self._turn - 1) % len(self.cast)]

    def _apply_host(self, host: dict) -> None:
        self.host = host
        # Host bawaan yang dibuat ulang di mesin GPU tetap memakai detail karakter lengkap dari aplikasi.
        c = CHARACTERS.get(host["id"]) or SimpleNamespace(**host)
        self._persona = persona([c])
        self._set_prompts()
        self.speaker.voices[None] = (self._voice(c)[0], 1.0)

    async def set_host(self, cid: str) -> None:
        """Pilih host realistis. LiveTalking harus dinyalakan ulang untuk ini, jadi tidak bisa di tengah live."""
        if self.running or self.shopee_session_id and not self.stop_reason:
            raise RuleViolation("Host realistis tidak bisa diganti di tengah live. Akhiri live dulu.")
        host = next((h for h in (await self.gpu.hosts())["hosts"] if h["id"] == cid), None)
        if host is None:
            raise KeyError(cid)
        if self.shop_id:
            choose_avatar(self.sm, binding_id(cid), self.shop_id)
        await self.gpu.select(cid)
        with self.sm() as s:
            s.merge(AppSetting(key="real_host", value=json.dumps(host, ensure_ascii=False), updated_at=utcnow()))
            s.commit()
        self._apply_host(host)
        self.bus.publish({"type": "character", "id": cid, "name": host["name"]})

    async def _ready_host(self, shop_id: int) -> None:
        """Pastikan mesin GPU menayangkan wajah yang dipilih dan siap bicara sebelum sesi Shopee dibuat."""
        if self.host is None:
            raise RuleViolation("Pilih host dulu di dashboard, menu Pengaturan.")
        choose_avatar(self.sm, binding_id(self.host["id"]), shop_id)
        if (await self.gpu.hosts()).get("active") != self.host["id"]:
            await self.gpu.select(self.host["id"])
        for _ in range(self.HOST_WAIT_SEC):
            if await self.gpu.health():
                return
            await asyncio.sleep(1)
        raise RuntimeError("LiveTalking belum siap. Periksa log container livetalking.")

    HOST_WAIT_SEC = 180  # memuat model dan ratusan frame wajah

    def activity(self) -> dict:
        """Apa yang sedang dikerjakan AI, untuk layar pantau. Hanya membaca memori; panggil dari event loop."""
        if not self.running:
            return {"doing": "off"}
        nxt = [{"kind": x.kind, "text": x.text, "asked": x.asked} for x in sorted(self.queue._queue)[:3]]
        nxt += [{"kind": x.kind, "text": x.text, "asked": None} for x in itertools.islice(self.script_lines, 3)]
        thinking = [dict(v) for v in list(self._thinking.values())[:5]]
        doing = ("speaking" if self._speaking else "paused" if self.paused else "thinking" if thinking
                 else "writing" if self._writing else "waiting")
        return {"doing": doing, "speaking": self._speaking, "thinking": thinking, "writing": self._writing,
                "next": nxt[:3], "waiting": self.queue.qsize(), "product": self.focus_name}

    async def start(self, title: str, cover_image_url: str = "", description: str = "Live dengan host AI") -> int:
        shop_id = self.shop_id
        # Dipelajari sekali per live supaya prompt tetap sama sepanjang live dan bisa di-cache.
        self._manners = await asyncio.to_thread(manners.learn, self.sm, self.s.data_dir)
        self._set_prompts()
        if self.stage is not None:
            self._apply_cast(self.choose(self.plan))
            if shop_id:  # latihan tanpa toko tidak mengunci host
                claim_hosts(self.sm, self.cast, shop_id)
        elif self.gpu is not None:
            await self._ready_host(shop_id)
        else:
            ensure_avatar_binding(self.sm, self.s.avatar_id, shop_id)
        is_test = self.is_test  # aturan 6
        if not cover_image_url:
            cover_image_url = await self.live.upload_image(self.s.data_dir / "cover.jpg")
        title = title[:200]
        sid = await self.live.create_session(title, cover_image_url, description, is_test=is_test)
        self.shopee_session_id = sid  # dicatat segera: kalau langkah berikutnya gagal, sesi tetap bisa diakhiri
        detail = await self.live.get_session_detail(sid)
        stream = (detail.get("stream_url_list") or [{}])[0]
        products = [p.item_id for p in self.kb.products()]
        if products:
            await self.live.add_items(sid, products)

        with self.sm() as s:
            rec = LiveSession(shopee_session_id=sid, shop_id=shop_id, host_type="ai", is_test=is_test, title=title)
            s.add(rec)
            s.commit()
            self.session_id = rec.id

        if self.compositor is not None:
            from ..shopee.client import push_address

            loop = asyncio.get_running_loop()
            self.compositor.on_failure = lambda r: loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(self.emergency_stop(f"compositor: {r}")))
            if self.stage is not None:  # siapkan gambar dulu: kalau tidak, bibir mendahului suara di kalimat pertama
                await asyncio.to_thread(self.stage.warm, self.compositor.w, self.compositor.h)
            self.compositor.start(push_address(stream))
        await self.live.start_session(sid, stream.get("domain_id", 0))

        if self.stop_reason:  # compositor gagal atau admin menekan stop selagi live disiapkan
            await self._abort_start(sid)
        self.running = True
        self.speaker.on_start = self._prefetch
        if self.stage is not None:
            remember_cast(self.sm, self.cast)  # live berikutnya memakai host lain
        await self._next_product()  # langsung sorot produk pertama
        if not self.running:
            await self._abort_start(sid)
        self.bus.publish({"type": "status", "state": "live", "session_id": self.session_id, "is_test": is_test})
        log.info("Live dimulai: sesi %s (uji=%s)", sid, is_test)
        self._tasks = [
            asyncio.create_task(self._poll_comments(), name="poll"),
            asyncio.create_task(self._main_loop(), name="main"),
            asyncio.create_task(self._metrics_loop(), name="metrics"),
        ]
        if self.kb_job is not None:
            self._tasks.append(asyncio.create_task(self._hot_stock_loop(), name="hotstock"))
        return self.session_id

    async def _abort_start(self, sid: int) -> None:
        """Stop datang saat live disiapkan. end_session mungkin terkirim sebelum start_session, jadi akhiri sekali lagi."""
        self.running = False
        try:
            await self.live.end_session(sid)
        except Exception as e:  # noqa: BLE001 - biasanya karena sudah berakhir
            log.warning("end_session setelah batal mulai: %s", e)
        raise RuntimeError(f"Live dihentikan sebelum mulai: {self.stop_reason}")

    async def wait(self) -> None:
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def emergency_stop(self, reason: str = "tombol stop darurat") -> None:
        """Hentikan bicara seketika, akhiri sesi di Shopee. Tidak memutar rekaman pengganti."""
        if not self.running and self.stop_reason:
            return
        self.running = False
        self.stop_reason = reason
        log.warning("STOP: %s", reason)
        if self._current:
            self._current.cancel()
        try:
            await self.speaker.interrupt()
        except Exception:
            pass
        if self.compositor is not None:
            await asyncio.to_thread(self.compositor.stop)  # bisa menunggu ffmpeg; jangan menahan dashboard
        try:
            if self.shopee_session_id:
                await self.live.end_session(self.shopee_session_id)
        except Exception as e:
            log.error("Gagal end_session: %s", e)
        for t in [*self._tasks, *self._answers, *([self._refill] if self._refill else [])]:
            if t is not asyncio.current_task():
                t.cancel()
        with self.sm() as s:
            rec = s.get(LiveSession, self.session_id) if self.session_id else None
            if rec:
                rec.ended_at, rec.end_reason = utcnow(), reason[:200]
                s.commit()
        self.bus.publish({"type": "status", "state": "stopped", "reason": reason})

    def pause(self) -> None:
        self.paused = True
        self.bus.publish({"type": "status", "state": "paused"})

    def resume(self) -> None:
        self.paused = False
        self.bus.publish({"type": "status", "state": "live"})

    def say_manual(self, text: str, comment_id: int | None = None) -> None:
        """Ambil alih: admin mengetik, AI mengucapkan (prioritas tertinggi)."""
        if comment_id:
            with self.sm() as s:
                c = s.get(Comment, comment_id)
                if c is None or c.session_id != self.session_id:
                    raise KeyError(comment_id)
                c.status, c.reply_text = "manual", text
                s.commit()
            self.bus.publish({"type": "comment_update", "id": comment_id, "status": "manual"})
        self.queue.put_nowait(Spoken(PRIO_MANUAL, next(self.seq), "manual", text, comment_id=comment_id))
        self._interrupt_if_low_priority()

    def ignore_comment(self, comment_id: int) -> None:
        with self.sm() as s:
            c = s.get(Comment, comment_id)
            if c is None or c.session_id != self.session_id:
                raise KeyError(comment_id)
            c.status = "ignored"
            s.commit()
        self.bus.publish({"type": "comment_update", "id": comment_id, "status": "ignored"})

    async def ban_user(self, user_id: str) -> None:
        await self.live.ban_user(self.shopee_session_id, int(user_id))

    @staticmethod
    def _dedupe_key(c: dict) -> str:
        if c.get("comment_id"):
            return f"id:{c['comment_id']}"
        raw = f"{c.get('user_id')}|{c.get('comment') or c.get('content')}|{c.get('create_time', '')}"
        return hashlib.sha1(raw.encode()).hexdigest()

    async def _poll_comments(self) -> None:
        while self.running:
            try:
                items = await self.live.get_latest_comments(self.shopee_session_id)
            except Exception as e:
                log.warning("Gagal baca komentar: %s", e)
                self.bus.publish({"type": "alert", "level": "warn", "text": f"Gagal baca komentar: {e}"})
                items = []
            for c in items:
                key = self._dedupe_key(c)
                if key in self._seen_keys:
                    continue
                self._seen_keys.add(key)
                try:
                    await self._on_comment(c, key)
                except Exception:  # satu komentar aneh tidak boleh menghentikan pembacaan komentar
                    log.exception("Komentar dilewati")
            await asyncio.sleep(self.s.comment_poll_interval * self.s.time_scale)

    async def _on_comment(self, c: dict, key: str) -> None:
        # Postgres menolak karakter NUL dan teks yang melebihi lebar kolom.
        text = str(c.get("comment") or c.get("content") or "").replace("\0", "").strip()[:2000]
        username = str(c.get("username") or c.get("user_name") or "kak").replace("\0", "")[:120]
        tri = triage(text)
        norm = " ".join(text.lower().split())
        if tri.category == "question" and self.chat_reply:
            last = self._recent_questions.get(norm)
            if last is not None and self.clock() - last < DUPLICATE_WINDOW_SEC * self.s.time_scale:
                tri = type(tri)("duplicate", 0)  # pertanyaan sama baru saja dijawab
            else:
                self._recent_questions[norm] = self.clock()
                if len(self._recent_questions) > 500:  # live semalaman: buang yang paling lama
                    self._recent_questions.pop(next(iter(self._recent_questions)))
        # "seen": obrolan biasa, tidak perlu jawaban. Jangan "skipped": status itu masuk antrean admin.
        status = {"question": "queued", "greeting": "answered", "spam": "ignored", "abuse": "ignored",
                  "duplicate": "duplicate"}.get(tri.category, "seen")
        if not self.chat_reply and status != "ignored":
            status = "seen"
        with self.sm() as s:
            row = Comment(session_id=self.session_id, dedupe_key=key[:120], user_id=str(c.get("user_id") or "")[:64],
                          username=username, text=text, category=tri.category, status=status)
            s.add(row)
            s.commit()
            cid = row.id
        self.stats["comments"] += 1
        self.bus.publish({"type": "comment", "id": cid, "username": username, "text": text,
                          "category": tri.category, "status": status})

        if not self.chat_reply:
            return
        name = spoken_name(username)
        feel = mood(text) if tri.category == "other" else None
        if feel:
            self._reaction = (feel, name, self.clock())  # hanya yang terbaru: orang juga menanggapi yang barusan
            self._greeted.add(name)
        if self.stage is not None and tri.category in ("question", "greeting", "other"):
            self.stage.react({"laugh": "laugh", None: "notice" if tri.category == "question" else "nod"}.get(feel, "happy"))
        if name not in self._greeted and tri.category in ("greeting", "question", "other"):
            self._greeted.add(name)
            if tri.category != "question":  # penanya akan disebut namanya di jawaban
                self._greet_names.append(name)
        if tri.category == "question":
            t = asyncio.create_task(self._answer(cid, name, text, self.clock()))
            self._answers.add(t)
            t.add_done_callback(self._answers.discard)

    async def _answer(self, cid: int, name: str, text: str, received: float) -> None:
        self._thinking[cid] = {"username": name, "text": text}
        async with self._answer_sem:
            try:
                res = await self.replies.answer(name, text, self.focus_item_id)
            except Exception as e:  # tanpa ini pertanyaan hilang diam-diam, tidak dijawab dan tidak sampai ke admin
                log.exception("Mesin balasan gagal")
                res = ReplyResult(escalation_line(name), escalated=True, admin_note=f"mesin balasan gagal: {err_text(e)}")
            finally:
                self._thinking.pop(cid, None)
        if self.platform == "tiktok" and not res.escalated and "shopee" in res.text.lower():
            res = ReplyResult(escalation_line(name), escalated=True, admin_note="jawabannya memakai kebijakan Shopee",
                              rejected_draft=res.text, latency_ms=res.latency_ms)
        with self.sm() as s:
            c = s.get(Comment, cid)
            if c is None or c.status in ("manual", "ignored"):  # admin sudah menangani
                return
            c.reply_text = res.text
            c.ready_ms = int((self.clock() - received) * 1000 / self.s.time_scale)
            if res.escalated:
                c.status, c.admin_note = "escalated", res.admin_note
            username, user_id = c.username, c.user_id
            s.commit()
        if res.escalated:
            self.stats["escalated"] += 1
            self.bus.publish({"type": "escalation", "id": cid, "username": username, "user_id": user_id, "text": text,
                              "note": res.admin_note, "draft": res.rejected_draft})
            self.bus.publish({"type": "comment_update", "id": cid, "status": "escalated"})
        self.bus.publish({"type": "reply_ready", "id": cid, "text": res.text, "llm_ms": res.latency_ms,
                          "escalated": res.escalated})
        self.queue.put_nowait(Spoken(PRIO_REPLY, next(self.seq), "escalate" if res.escalated else "reply", res.text,
                                     res.fact_ids, res.item_ids[0] if res.item_ids else None, cid, received,
                                     asked={"username": name, "text": text}))
        if self._speaking:  # kalimat yang sedang diucapkan diselesaikan dulu, lalu jawabannya disambung tanpa jeda
            self._prefetch()

    def _interrupt_if_low_priority(self) -> None:
        if self._current and not self._current.done() and self._current_kind in INTERRUPTIBLE:
            self.stats["interrupted"] += 1
            self._current.cancel()

    async def _main_loop(self) -> None:
        while self.running:
            if self.paused:
                await asyncio.sleep(0.2)
                continue
            try:
                sp = await self._next_utterance()
            except Exception:  # noqa: BLE001 - gangguan database sesaat tidak boleh membuat live diam selamanya
                log.exception("Gagal memilih ucapan berikutnya")
                await asyncio.sleep(1)
                continue
            if sp is None:
                await asyncio.sleep(0.2 * self.s.time_scale)
                continue
            self._current_kind = sp.kind
            self._current = asyncio.create_task(self._speak(sp))
            try:
                await self._current
            except asyncio.CancelledError:
                if not self.running:
                    return
                if sp.started:
                    await self.speaker.interrupt()
                    self.bus.publish({"type": "interrupted", "text": sp.text})
                    if sp.media:  # langkah demo tidak boleh terlewat: diulang setelah komentar dijawab
                        self._requeue(sp)
                else:  # belum sempat diucapkan: kembalikan ke antrean
                    self._requeue(sp)
            except Exception as e:
                log.exception("Gagal bicara")
                self.bus.publish({"type": "alert", "level": "error", "text": f"Gagal bicara: {e}"})
                await asyncio.sleep(1)
            finally:
                self._current, self._current_kind = None, None

    async def _next_utterance(self) -> Spoken | None:
        now = self.clock()
        while not self.queue.empty():
            sp = self.queue.get_nowait()
            if sp.kind in ("reply", "escalate"):
                if not self.chat_reply:
                    self._mark_skipped(sp.comment_id)
                    continue
                if self._handled_by_admin(sp.comment_id):
                    continue  # admin sudah menjawab atau mengabaikan selagi jawaban AI mengantre
                if sp.received_mono and now - sp.received_mono > REPLY_MAX_AGE_SEC:
                    self._mark_skipped(sp.comment_id)
                    continue
                host = self._coming_host()
                if sp.kind == "escalate" and host and sp.asked:
                    sp.text = f'{random.choice(BRIDGES)} {host.checking.format(n=spoken_name(sp.asked["username"]))}'
            return sp
        ts = self.s.time_scale
        if self._reaction and now - self._last_reaction >= self.s.reaction_min_gap_sec * ts:
            (feel, name, at), self._reaction = self._reaction, None
            if now - at < REACTION_MAX_AGE_SEC * ts:
                self._last_reaction = now
                host = self._coming_host()
                line = random.choice([x for x in (host.reactions if host else REACTIONS)[feel] if x != self._last_line])
                self._last_line = line
                return Spoken(PRIO_GREET, next(self.seq), "react", line.format(n=name))
        if self._greet_names and now - self._last_greet >= self.s.greet_min_gap_sec * ts:
            names, self._greet_names = self._greet_names[:3], self._greet_names[3:]
            self._last_greet = now
            who = ", ".join(f"Kak {n}" for n in names)
            return Spoken(PRIO_GREET, next(self.seq), "greet",
                          f"Halo {who}, selamat datang di live kami! Mau tanya apa aja langsung tulis di komentar ya.")
        # Naskah ditulis LLM di latar belakang: selama menunggu, jawaban komentar dan teks admin tetap bisa diucapkan.
        if self._refill is not None and self._refill.done():
            t, self._refill = self._refill, None
            if not t.cancelled() and t.exception() is not None:
                log.error("Naskah gagal disiapkan", exc_info=t.exception())
        if self._refill is None:
            if now - self._last_voucher >= self.s.voucher_every_sec * ts:
                self._last_voucher = now
                self._refill = asyncio.create_task(self._insert_segment("voucher"))
            elif now - self._last_cta >= self.s.cta_every_sec * ts:
                self._last_cta = now
                self._refill = asyncio.create_task(self._insert_segment("cta"))
            elif len(self.script_lines) < REFILL_BELOW and now >= self._refill_at:
                self._refill_at = now + 5 * ts  # LLM sedang gagal: jangan dipanggil terus tanpa jeda
                self._refill = asyncio.create_task(self._next_product())
        if self.script_lines:
            ln = self.script_lines.popleft()
            prio = PRIO_PROMO if ln.kind in ("cta", "voucher") else PRIO_SCRIPT
            return Spoken(prio, next(self.seq), ln.kind, ln.text, ln.fact_ids, ln.item_id, media=ln.media)
        if self._refill is not None:  # naskah masih ditulis: tetap mengobrol
            text = filler(self.guard.is_repeat, self.chat_reply)
            if text:
                return Spoken(PRIO_SCRIPT, next(self.seq), "topic", text)
        return None

    def _prefetch(self) -> None:
        """Siapkan suara untuk ucapan yang paling mungkin berikutnya."""
        nxt = min((q for q in self.queue._queue if q.kind == "reply"), default=None)
        text = nxt.text if nxt else self.script_lines[0].text if self.script_lines else None
        if not text or not hasattr(self.speaker, "prepare"):
            return
        t = asyncio.create_task(self.speaker.prepare(text, self.cast[self._turn % len(self.cast)] if self.cast else None))
        self._answers.add(t)  # ikut dibatalkan saat live berhenti
        t.add_done_callback(self._prefetched)

    def _prefetched(self, t: asyncio.Task) -> None:
        self._answers.discard(t)
        if not t.cancelled() and t.exception() is not None:  # dicoba lagi saat gilirannya, dan gagalnya dilaporkan di sana
            log.warning("Suara berikutnya belum bisa disiapkan: %s", t.exception())

    async def _insert_segment(self, kind: str) -> None:
        self.script_lines.extendleft(reversed(await self._write(self.focus_item_id, kind)))

    async def _write(self, item_id: int | None, kind: str, step: str | None = None) -> list[ScriptLine]:
        self._writing = kind
        try:
            lines = await self.script.segment(item_id, kind, step=step)
            return [x for x in lines if self.platform != "tiktok" or "shopee" not in x.text.lower()]
        finally:
            self._writing = None

    def _handled_by_admin(self, comment_id: int | None) -> bool:
        if not comment_id:
            return False
        with self.sm() as s:
            c = s.get(Comment, comment_id)
            return c is not None and c.status in ("manual", "ignored")

    async def _next_product(self) -> None:
        products = [p for p in self.kb.products() if any(v.stock > 0 for v in p.variants)]
        if not products:
            lines = await self._write(None, "break")
            self.script_lines.extend(lines)
            return
        ids = [p.item_id for p in products]
        if self._product_cycle is None or self._planned not in ids:
            self._product_cycle = itertools.cycle(ids)
        nxt = next(self._product_cycle)
        first, self._planned = self._planned is None, nxt
        if nxt == ids[0] and not first:
            self._rotations += 1
            if self._rotations % 2 == 0:  # jeda tiap 2 putaran
                self.script_lines.extend(await self._write(None, "break"))
        product = next(p for p in products if p.item_id == nxt)
        if self.kb_job is not None:
            await self.kb_job.refresh_item(nxt)
        if first:
            await self._focus(nxt)
        # Tiap bagian langsung masuk antrean begitu jadi, supaya obrolan tidak menunggu semuanya selesai.
        wrote = len(self.script_lines)
        if product.clip_path and self.compositor is not None:
            self.script_lines.extend(await self._write(nxt, "clip"))
        self.script_lines.extend(await self._write(nxt, "detail"))
        await self._write_demo(nxt)
        self.script_lines.extend(replace(x, kind="topic") for x in await self._write(nxt, "topic"))
        if not wrote and not self.script_lines:
            await self._focus(nxt)  # naskahnya gagal ditulis: produknya tetap disorot

    async def _focus(self, item_id: int) -> None:
        """Sorot produk saat host mulai membicarakannya, bukan saat naskahnya mulai ditulis."""
        product = next((p for p in self.kb.products() if p.item_id == item_id), None)
        if product is None or item_id == self.focus_item_id:
            return
        self.focus_item_id, self.focus_name = item_id, product.name
        try:
            await self.live.show_item(self.shopee_session_id, item_id)
        except Exception as e:
            log.warning("Gagal sorot produk %s: %s", item_id, e)
        self.bus.publish({"type": "focus", "item_id": item_id, "name": product.name})
        if product.clip_path and self.compositor is not None:
            # Klip demo asli diputar bersama avatar yang tetap bicara (aturan 3).
            self.compositor.show_clip(product.clip_path, seconds=25)

    async def _write_demo(self, item_id: int) -> None:
        """Demo produk langkah demi langkah: gambar tiap langkah tampil selama kalimatnya diucapkan."""
        with self.sm() as s:
            steps = s.scalars(select(DemoStep).where(DemoStep.item_id == item_id).order_by(DemoStep.id)).all()
        for st in steps:
            path = self.s.data_dir / "demo" / st.media
            if not path.exists():
                log.warning("Berkas demo hilang: %s", path)
                continue
            lines = await self._write(item_id, "demo", st.text) or [ScriptLine(st.text, ["demo:langkah"], item_id)]
            self.script_lines.extend(replace(ln, media=str(path)) for ln in lines[:2])

    def _requeue(self, sp: Spoken) -> None:
        if sp.kind in ("script", "topic", "cta", "voucher"):
            self.script_lines.appendleft(ScriptLine(sp.text, sp.fact_ids, sp.item_id, sp.kind, sp.media))
        else:
            self.queue.put_nowait(sp)

    async def _speak(self, sp: Spoken) -> None:
        sp.started = True
        if sp.item_id and sp.kind in ("script", "topic"):
            await self._focus(sp.item_id)
        with self.sm() as s:
            u = Utterance(session_id=self.session_id, kind=sp.kind, text=sp.text, fact_ids=sp.fact_ids,
                          item_id=sp.item_id, comment_id=sp.comment_id, spoken_at=utcnow())
            s.add(u)
            if sp.comment_id and sp.kind in ("reply", "escalate", "manual"):
                c = s.get(Comment, sp.comment_id)
                if c:
                    if c.status == "queued":
                        c.status = "answered"
                    c.answered_at = utcnow()
                    c.latency_ms = int((self.clock() - sp.received_mono) * 1000 / self.s.time_scale) \
                        if sp.received_mono else None
            s.commit()
        if self.stage is not None and sp.kind in ("reply", "escalate", "react"):
            self.stage.react("nod" if sp.kind != "react" else "happy")
        if sp.kind == "reply":
            self.stats["answered"] += 1
            self.bus.publish({"type": "comment_update", "id": sp.comment_id, "status": "answered"})
        self.guard.add(sp.text)
        self.bus.publish({"type": "utterance", "kind": sp.kind, "text": sp.text, "fact_ids": sp.fact_ids,
                          "comment_id": sp.comment_id})
        who = self._next_speaker()
        self._speaking = {"kind": sp.kind, "text": sp.text, "asked": sp.asked, "since": time.time(),
                          "who": CHARACTERS[who].name if who and len(self.cast) > 1 else "", "demo": bool(sp.media)}
        if sp.media and self.compositor is not None:
            try:
                await asyncio.to_thread(self.compositor.show_clip, sp.media, 60)
            except Exception as e:  # noqa: BLE001 - berkas rusak: tetap bicara, tanpa gambar
                log.warning("Gambar demo gagal ditampilkan: %s", e)
        try:
            await self.speaker.say(sp.text, who)
        finally:
            self._speaking = None
            if sp.media and self.compositor is not None:
                nxt = self.script_lines[0] if self.script_lines else None
                if nxt is None or nxt.media != sp.media:
                    self.compositor.hide_clip()

    def _mark_skipped(self, comment_id: int | None) -> None:
        if not comment_id:
            return
        self.stats["skipped"] += 1
        with self.sm() as s:
            c = s.get(Comment, comment_id)
            if c and c.status == "queued":
                c.status = "skipped"
                s.commit()
        self.bus.publish({"type": "comment_update", "id": comment_id, "status": "skipped"})

    async def _metrics_loop(self) -> None:
        while self.running:
            await asyncio.sleep(60 * self.s.time_scale)
            try:
                data = await self.live.get_session_metric(self.shopee_session_id)
                with self.sm() as s:
                    s.add(SessionMetric(session_id=self.session_id, data=data))
                    s.commit()
                self.bus.publish({"type": "metric", "data": data, "stats": self.stats})
            except Exception as e:
                log.warning("Gagal ambil metrik: %s", e)

    async def _hot_stock_loop(self) -> None:
        while self.running:
            await asyncio.sleep(self.s.kb_hot_stock_interval * self.s.time_scale)
            if self.focus_item_id:
                await self.kb_job.refresh_item(self.focus_item_id)

    def unanswered(self, limit: int = 100) -> list[Comment]:
        with self.sm() as s:
            return list(s.scalars(
                select(Comment).where(Comment.session_id == self.session_id,
                                      Comment.status.in_(["escalated", "skipped", "queued"]))
                .order_by(Comment.id.desc()).limit(limit)))

