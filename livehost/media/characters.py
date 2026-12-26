"""Host realistis: 8 wanita buatan AI di studio, sendirian atau berdua, bicara tanpa GPU.

Tiap folder `hosts/<id>/` berisi satu karakter lengkap:
  host.json   nama, penampilan, sifat, gaya bicara, tinggi suara, dan letak wajah
  cut.webp    foto 720x1280 tanpa latar, mulut tertutup
  mouth.webp  bentuk mulut 1..4 berjajar ke samping, transparan di luar area mulut
  blink.webp  area mata saat berkedip

host.json adalah satu-satunya sumber detail karakter: dipakai dashboard, prompt AI, dan layar live, jadi penampilan dan
gaya bicaranya sama di setiap live, di Shopee maupun TikTok. Berkasnya dibuat dengan tools/make_photo_host.py.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

W, H = 720, 1280  # kanvas foto host
MOUTHS = 5  # 0 tertutup .. 4 terbuka lebar
MAX_CAST = 2
HERE = Path(__file__).parent
TABLE_Y = .70  # tepi belakang meja studio, bagian dari tinggi layar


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
    pitch: float  # tinggi suara kalau memakai satu model Piper untuk semua host
    voice: str  # id suara ElevenLabs
    head: tuple[int, int, int]  # x tengah wajah, y mata, lebar wajah
    mouth: tuple[int, int, int, int]  # kotak area mulut di foto
    eyes: tuple[int, int, int, int]  # kotak area mata di foto


def _load() -> dict[str, Host]:
    out = {}
    for p in (HERE / "hosts").glob("*/host.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        order = d.pop("order")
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
            lines.append("  Kalimat khas, dipakai sesekali dan divariasikan: " + " ".join(f'"{p}"' for p in c.phrases))
            lines.append(f"  Penampilan di layar: {c.look}. Rambut: {c.hair} Pakaian: {c.outfit}")
    lines += ["- Pertanyaan ringan tentang nama atau penampilan boleh dijawab dari bagian ini tanpa FAKTA. Jangan mengarang "
              "detail lain, dan jangan menyebut pakaian host dijual kecuali ada di FAKTA.",
              "- Jangan mengaku merasakan atau memakai produk sendiri; jelaskan cara pakainya.",
              "- Jangan menirukan logat secara berlebihan atau menjadikan daerah bahan lelucon.\n"]
    return "\n".join(lines)


# ---- gambar ----

def _slot(n: int, i: int, demo: bool) -> tuple[float, float, float]:
    """x wajah, y mata, dan lebar wajah untuk host ke-i dari n (bagian dari ukuran layar)."""
    y = .19 if demo else .32
    if n == 1:
        return .5, y, .27 if demo else .32
    return (.27, .73)[i], y + (.012 if i else 0), .23 if demo else .25


@lru_cache(maxsize=4)
def _photos(cid: str) -> tuple[Image.Image, Image.Image, Image.Image]:
    return tuple(Image.open(HERE / "hosts" / cid / f"{n}.webp").convert("RGBA") for n in ("cut", "mouth", "blink"))


@lru_cache(maxsize=80)
def _sprite(cid: str, w: int, h: int, face_w: float, mouth: int, blink: int, studio: str):
    """(gambar dengan warna x alpha, titik wajah) pada ukuran keluaran, siap ditempel cepat."""
    c, (cut, mouths, shut) = CHARACTERS[cid], _photos(cid)
    img = cut.copy()
    if mouth:
        x0, y0, x1, y1 = c.mouth
        img.alpha_composite(mouths.crop(((mouth - 1) * (x1 - x0), 0, mouth * (x1 - x0), y1 - y0)), (x0, y0))
    if blink:
        if blink == 1:  # kelopak setengah jalan, hanya satu frame
            shut = shut.copy()
            shut.putalpha(shut.getchannel("A").point(lambda v: v * 11 // 20))
        img.alpha_composite(shut, c.eyes[:2])
    k = face_w * w / c.head[2]
    img = img.resize((round(W * k), round(H * k)), Image.LANCZOS)
    a = np.asarray(img).astype(np.uint16)
    alpha = a[..., 3:4]
    light = np.array(STUDIOS[studio].get("light", [1, 1, 1]), np.float32)  # warna lampu studio ikut jatuh ke host
    a[..., :3] = np.minimum(a[..., :3] * light, 255).astype(np.uint16)
    a[..., :3] = a[..., :3] * alpha // 255
    # Warna sudah dikali alpha; mode RGBX supaya Pillow memutar keempat kanal apa adanya.
    return Image.frombuffer("RGBX", img.size, a.astype(np.uint8).tobytes(), "raw", "RGBX", 0, 1), (c.head[0] * k, c.head[1] * k)


@lru_cache(maxsize=4)
def _studio(sid: str, w: int, h: int) -> tuple[np.ndarray, int]:
    """Latar studio dengan tepi meja tepat di TABLE_Y. Bagian meja ditempel lagi di depan host."""
    img = Image.open(HERE / "studios" / f"{sid}.jpg").convert("RGB")
    cut, ty = round(STUDIOS[sid]["table"] * img.height), round(TABLE_Y * h)
    out = Image.new("RGB", (w, h))
    out.paste(img.crop((0, 0, img.width, cut)).resize((w, ty), Image.LANCZOS), (0, 0))
    out.paste(img.crop((0, cut, img.width, img.height)).resize((w, h - ty), Image.LANCZOS), (0, ty))
    a = np.array(out, np.float32)
    # Bayangan lembut host di sepanjang tepi belakang meja
    d, x = np.arange(h - ty, dtype=np.float32) / (h * .045), np.linspace(-1, 1, w, dtype=np.float32)
    a[ty:] *= (1 - .30 * np.exp(-d)[:, None] * np.clip(1.25 - np.abs(x) ** 3, 0, 1)[None])[..., None]
    return a.astype(np.uint8), ty


def _paste(out: np.ndarray, img: Image.Image, x: float, y: float, bottom: int, lean: float, tall: float) -> None:
    """Tempel host. Badan bertumpu di tepi meja: `lean` memiringkan ke samping, `tall` naik turun (napas, anggukan)."""
    w = out.shape[1]
    top = max(0, int(y) - 12)
    pad = int(abs(lean) * (bottom - y)) + 2
    x0, x1 = max(0, int(x) - pad), min(w, int(x + img.width) + pad + 1)
    if x0 >= x1 or top >= bottom:
        return
    base = bottom - top
    # titik keluaran (u, v) -> titik foto; baris `base` tidak bergerak
    a = np.asarray(img.transform((x1 - x0, base), Image.AFFINE,
                                 (1, lean, x0 - x - lean * base, 0, 1 / tall, bottom - y - base / tall), Image.BILINEAR))
    dst = out[top:bottom, x0:x1]
    inv = 255 - a[..., 3:4].astype(np.uint16)
    dst[:] = np.minimum(a[..., :3] + (dst * inv // 255), 255)


def panel_size(w: int, h: int) -> tuple[int, int]:
    return round(w * .9) // 2 * 2, round(h * .38) // 2 * 2


@lru_cache(maxsize=2)
def _panel_mask(pw: int, ph: int) -> np.ndarray:
    m = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=pw // 24, fill=255)
    return (np.asarray(m) > 127)[..., None]


def scene(cast, w: int, h: int, moves=(), studio: str = "", panel: np.ndarray | None = None) -> np.ndarray:
    """Satu frame RGB studio. `moves`: (mulut, kedip 0 terbuka 1 setengah 2 tertutup, dx, dy) per host. `panel`: gambar demo produk di depan host."""
    studio = studio if studio in STUDIOS else DEFAULT_STUDIO
    back, ty = _studio(studio, w, h)
    out = back.copy()
    for i, cid in enumerate(cast):
        mouth, blink, dx, dy, lean, tall = (*(moves[i] if i < len(moves) else (0, 0, 0, 0)), 0, 1)[:6]
        fx, fy, fw = _slot(len(cast), i, panel is not None)
        img, (hx, hy) = _sprite(cid, w, h, fw, max(0, min(MOUTHS - 1, mouth)), blink, studio)
        _paste(out, img, fx * w - hx + dx, fy * h - hy + dy, ty, lean, tall)
    if panel is not None:
        pw, ph = panel_size(w, h)
        x, y = (w - pw) // 2, round(h * .385)
        dst = out[y:y + ph, x:x + pw]
        np.copyto(dst, panel, where=_panel_mask(pw, ph))
    return out


def warm(cast, w: int, h: int, studio: str = "") -> None:
    """Gambar semua keadaan mulut lebih dulu supaya siaran tidak tersendat."""
    studio = studio if studio in STUDIOS else DEFAULT_STUDIO
    _studio(studio, w, h)
    for demo in (False, True):
        for i, cid in enumerate(cast):
            for m in range(MOUTHS):
                for b in (0, 1, 2):
                    _sprite(cid, w, h, _slot(len(cast), i, demo)[2], m, b, studio)


def portrait(cid: str) -> np.ndarray:
    """Foto kartu pemilih: kepala dan bahu, 270x300."""
    return scene([cid], 432, 768)[60:420, 54:378]
