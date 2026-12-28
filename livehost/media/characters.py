"""Host realistis: 4 wanita buatan AI, duduk di meja studio, sendirian atau berdua, bicara dan bergerak tanpa GPU.

Tiap folder `hosts/<id>/` berisi satu karakter lengkap:
  host.json   nama, penampilan, sifat, gaya bicara, sifat gerak, letak wajah, dan sendi tubuh
  cut.webp    foto 720x1280 tanpa latar, mulut tertutup, tangan di meja
  mouth.webp  bentuk mulut: bukaan x lebar bibir
  eyes.webp   arah pandang dan kelopak

host.json adalah satu-satunya sumber detail karakter: dipakai dashboard, prompt AI, dan layar live, jadi penampilan dan
gaya bicaranya sama di setiap live, di Shopee maupun TikTok. Bahannya dibuat dengan tools/make_host_rig.py; badannya
digerakkan kerangka tulang di rig.py menurut acting.py.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

from . import rig
from .acting import Manner
from .rig import H, W, Pose

MAX_CAST = 2
HERE = Path(__file__).parent


@dataclass(frozen=True)
class Host:
    id: str
    name: str
    gender: str
    origin: str
    group: str
    look: str
    face: str
    hair: str
    outfit: str
    personality: str
    speech: str
    phrases: tuple[str, ...]
    answering: str  # cara menjawab penonton
    explaining: str  # cara menjelaskan produk
    checking: str  # kalimat saat harus bertanya ke admin
    reactions: dict[str, list[str]]  # tanggapan spontan: laugh, love, thanks, buy
    pitch: float  # tinggi suara kalau memakai satu model Piper untuk semua host
    voice: str  # id suara ElevenLabs
    head: tuple[int, int, int]  # x tengah wajah, y mata, lebar wajah
    mouth: tuple[int, int, int, int]  # kotak area mulut di foto
    eyes: tuple[int, int, int, int]  # kotak area mata di foto
    motion: Manner  # sifat gerak: besar gerak, tempo, tangan, senyum


def _load() -> dict[str, Host]:
    out = {}
    for p in (HERE / "hosts").glob("*/host.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        order = d.pop("order")
        del d["rig"]  # sendi tubuh, dibaca rig.py
        d["motion"] = Manner(**d.get("motion", {}))
        out[order] = Host(id=p.parent.name, **{k: tuple(v) if isinstance(v, list) else v for k, v in d.items()})
    return {out[k].id: out[k] for k in sorted(out)}


CHARACTERS: dict[str, Host] = _load()
STUDIOS: dict[str, dict] = json.loads((HERE / "studios" / "studios.json").read_text(encoding="utf-8"))
DEFAULT, DEFAULT_STUDIO = next(iter(CHARACTERS)), next(iter(STUDIOS))


def persona(cast) -> str:
    """Tambahan prompt. Aturan wajib tetap di atasnya; ini hanya mengubah nama, nada, dan detail penampilan."""
    lines = ["\nKARAKTER YANG DIBAWAKAN:"]
    if len(cast) > 1:
        a, b = cast[0].name, cast[1].name
        lines += [f"- Live ini dibawakan berdua: {a} dan {b}, dua host AI. Kalimat diucapkan bergantian, satu orang satu kalimat.",
                  "- Tulis seperti obrolan dua host yang saling menyambung. Jangan menyebut nama sendiri atau menulis nama "
                  "pembicara di depan kalimat, karena sistem yang menentukan siapa yang bicara.",
                  f"- Kalau ditanya siapa namanya, jawab: kami {a} dan {b}, host AI."]
    for c in cast:
        lines.append(f"- {'Namamu ' if len(cast) == 1 else ''}{c.name}, karakter host AI dari {c.origin}. "
                     "Tetap jujur bahwa kamu AI kalau ditanya.")
        style = " ".join(x for x in (getattr(c, "personality", ""), getattr(c, "speech", "")) if x)
        lines.append(f"  Sifat dan cara bicara: {style or 'Ramah, sopan, dan bersemangat, dengan bahasa Indonesia sehari-hari.'}")
        if isinstance(c, Host):
            lines.append(f"  Cara menjawab: {c.answering}")
            lines.append(f"  Cara menjelaskan produk: {c.explaining}")
            lines.append("  Kalimat khas, dipakai sesekali dan divariasikan: " + " ".join(f'"{p}"' for p in c.phrases))
            lines.append(f"  Penampilan di layar: {c.look}. Rambut: {c.hair} Pakaian: {c.outfit}")
    lines += ["- Pertanyaan ringan tentang nama atau penampilan boleh dijawab dari bagian ini tanpa FAKTA. Jangan mengarang "
              "detail lain, dan jangan menyebut pakaian host dijual kecuali ada di FAKTA.",
              "- Jangan mengaku merasakan atau memakai produk sendiri; jelaskan cara pakainya.",
              "- Jangan menirukan logat secara berlebihan atau menjadikan daerah bahan lelucon.\n"]
    return "\n".join(lines)


# ---- gambar ----

SHADOWS, LIFT = 10, .16  # jumlah tingkat bayangan, dan tinggi tangan saat bayangannya paling pudar
FACE = {1: .305, 2: .185}  # lebar wajah, bagian dari lebar layar


def _place(cast, w: int, h: int, demo: bool) -> tuple[float, list[tuple[float, float, float]]]:
    """(tepi belakang meja dalam piksel, [(skala, x, y) sudut foto tiap host])."""
    rigs, at = [rig.load(c) for c in cast], (.5,) if len(cast) == 1 else (.27, .73)
    ks = [FACE[len(cast)] * w / r.fw * (.80 if demo and len(cast) == 1 else 1) for r in rigs]
    if len(cast) == 1 and not demo:
        ks = [max(ks[0], 1.02 * w / W)]  # lengan sampai ke tepi layar
    eye = .20 if demo else .235 if len(cast) == 1 else .40
    table = max(eye * h + (r.table - r.eye[1]) * k for r, k in zip(rigs, ks))
    table = min(max(table, .55 * h), .82 * h)
    return table, [(k, round(x * w - r.eye[0] * k), round(table - r.table * k)) for r, k, x in zip(rigs, ks, at)]


def _studio(sid: str, w: int, h: int, ty: int) -> np.ndarray:
    """Latar studio dengan tepi belakang meja di baris `ty`."""
    img = Image.open(HERE / "studios" / f"{sid}.jpg").convert("RGB")
    cut = round(STUDIOS[sid]["table"] * img.height)
    out = Image.new("RGB", (w, h))
    out.paste(img.crop((0, 0, img.width, cut)).resize((w, ty), Image.LANCZOS), (0, 0))
    out.paste(img.crop((0, cut, img.width, img.height)).resize((w, h - ty), Image.LANCZOS), (0, ty))
    return np.array(out)


def _light(studio: str) -> np.ndarray:
    return np.array(STUDIOS[studio].get("light", [1, 1, 1]), np.float32)  # warna lampu studio ikut jatuh ke host


@lru_cache(maxsize=4)
def _set(cast: tuple[str, ...], w: int, h: int, studio: str, demo: bool):
    """Yang tidak bergerak: studio, meja, bayangan tangan di meja, dan tempat duduk tiap host."""
    table, seats = _place(cast, w, h, demo)
    ty = round(table)
    back = _studio(studio, w, h, ty).astype(np.float32)
    touch, spread = np.ones((h, w), np.float32), np.ones((h, w), np.float32)
    for cid, (k, ox, oy) in zip(cast, seats):
        body = np.zeros((h, w), np.float32)
        img, x0, y0, x1, y1 = rig.load(cid).draw(Pose(), w, h, k, ox, oy, _light(studio))
        body[y0:y1, x0:x1] = img[..., 3] / 255
        f = rig.load(cid).fw * k
        body[:ty] = 0
        for part, drop, blur, dark in ((touch, .03, .035, .42), (spread, .10, .14, .30)):  # menempel di meja, dan menyebar lembut
            sh = cv2.GaussianBlur(np.roll(body, round(f * drop), 0), (0, 0), max(.6, f * blur))
            sh[:ty] = 0
            part *= 1 - dark * sh
    backs = []
    for i in range(SHADOWS):  # makin tinggi tangan, makin pudar bayangan yang menempel
        up = i / (SHADOWS - 1)
        b = (back * ((touch + (1 - touch) * up) * (spread + (1 - spread) * up * .45))[..., None]).round().astype(np.uint8)
        b.setflags(write=False)
        backs.append(b)
    return backs, seats


def panel_size(w: int, h: int) -> tuple[int, int]:
    return round(w * .9) // 2 * 2, round(h * .38) // 2 * 2


@lru_cache(maxsize=2)
def _panel_mask(pw: int, ph: int) -> np.ndarray:
    m = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=pw // 24, fill=255)
    return (np.asarray(m) > 127)[..., None]


def scene(cast, w: int, h: int, poses=(), studio: str = "", panel: np.ndarray | None = None) -> np.ndarray:
    """Satu frame RGB studio. `poses`: keadaan sendi tiap host. `panel`: gambar demo produk di depan host."""
    studio = studio if studio in STUDIOS else DEFAULT_STUDIO
    backs, seats = _set(tuple(cast), w, h, studio, panel is not None)
    up = max((max(p.hands) for p in poses[:len(cast)]), default=0) / LIFT
    out = backs[round(min(up, 1) * (SHADOWS - 1))].copy()
    for i, (cid, (k, ox, oy)) in enumerate(zip(cast, seats)):
        img, x0, y0, x1, y1 = rig.load(cid).draw(poses[i] if i < len(poses) else Pose(), w, h, k, ox, oy, _light(studio))
        dst = np.ascontiguousarray(out[y0:y1, x0:x1])
        inv = cv2.cvtColor(255 - img[..., 3], cv2.COLOR_GRAY2BGR)
        out[y0:y1, x0:x1] = cv2.add(cv2.cvtColor(img, cv2.COLOR_BGRA2BGR), cv2.multiply(dst, inv, scale=1 / 255))
    if panel is not None:
        pw, ph = panel_size(w, h)
        x, y = (w - pw) // 2, round(h * .385)
        np.copyto(out[y:y + ph, x:x + pw], panel, where=_panel_mask(pw, ph))
    return out


def warm(cast, w: int, h: int, studio: str = "") -> None:
    """Siapkan foto dan latar lebih dulu supaya siaran tidak tersendat."""
    for demo in (False, True):
        _set(tuple(cast), w, h, studio if studio in STUDIOS else DEFAULT_STUDIO, demo)


def portrait(cid: str) -> np.ndarray:
    """Foto kartu pemilih: kepala dan bahu, 270x300."""
    return scene([cid], 432, 768)[40:400, 54:378]
