"""Karakter host bawaan: ilustrasi 2D khas Indonesia yang digambar dan digerakkan oleh kode ini.

Tidak butuh GPU, file gambar, atau rekaman orang. Semua tokoh fiktif dan jelas berupa ilustrasi, bukan tiruan
orang sungguhan. Badan digambar sekali lalu disimpan; mata dan mulut digambar per keadaan, dipilih per frame
mengikuti suara yang sedang diucapkan (lihat `stage.py`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

W, H = 720, 1280  # kanvas acuan; ukuran lain diperkecil dari sini
SS = 2  # digambar 2x lalu diperkecil supaya tepinya halus
MOUTHS = 5  # 0 tertutup .. 4 terbuka lebar
CX, CY = 360, 520  # titik tengah wajah
FACE = (212, 330, 508, 720)  # daerah yang berubah (alis, mata, mulut)


@dataclass(frozen=True)
class Character:
    id: str
    name: str
    gender: str  # perempuan | laki-laki
    origin: str
    look: str
    style: str  # tambahan gaya bicara untuk prompt
    skin: tuple[int, int, int]
    hair: tuple[int, int, int]
    outfit: tuple[int, int, int]
    accent: tuple[int, int, int]
    wall: tuple[int, int, int]
    head: str  # hijab | sanggul | panjang | bob | blangkon | peci
    wear: str  # tunik | kebaya | batik | blazer | surjan | kemeja


CHARACTERS: dict[str, Character] = {c.id: c for c in [
    Character("sari", "Sari", "perempuan", "Jakarta", "Hijab hijau zamrud dan tunik krem",
              "Hangat dan sabar seperti kakak sendiri. Sesekali bilang \"ya Kak\" dan \"boleh banget\".",
              (222, 168, 126), (45, 30, 26), (238, 222, 196), (16, 122, 92), (226, 238, 231), "hijab", "tunik"),
    Character("ayu", "Ayu", "perempuan", "Bali", "Sanggul dengan bunga kamboja dan kebaya kuning",
              "Lembut dan anggun. Boleh membuka dengan \"Om Swastiastu\" sesekali, tidak di setiap kalimat.",
              (205, 146, 102), (28, 20, 20), (244, 196, 72), (176, 38, 62), (248, 236, 214), "sanggul", "kebaya"),
    Character("dewi", "Dewi", "perempuan", "Solo", "Rambut panjang dan blus batik parang",
              "Santun, tutur katanya rapi dan tenang. Boleh sesekali menyapa \"Sugeng rawuh\".",
              (214, 156, 112), (40, 25, 22), (112, 62, 36), (240, 214, 164), (238, 228, 216), "panjang", "batik"),
    Character("intan", "Intan", "perempuan", "Bandung", "Rambut sebahu dan blazer biru muda",
              "Ceria dan gesit. Boleh sesekali memakai \"hayu atuh\" dan \"mangga\" yang mudah dipahami.",
              (230, 178, 138), (58, 36, 30), (104, 152, 196), (255, 255, 255), (229, 236, 246), "bob", "blazer"),
    Character("bima", "Bima", "laki-laki", "Yogyakarta", "Blangkon dan surjan lurik",
              "Kalem, ramah, dan humoris halus. Boleh sesekali menyapa \"Monggo\".",
              (190, 128, 86), (30, 22, 20), (92, 58, 40), (222, 184, 120), (236, 229, 214), "blangkon", "surjan"),
    Character("raka", "Raka", "laki-laki", "Makassar", "Peci hitam dan kemeja batik biru",
              "Semangat, tegas, dan jelas. Kalimatnya pendek dan langsung ke manfaat barang.",
              (176, 114, 76), (24, 18, 18), (24, 74, 122), (236, 206, 140), (222, 232, 240), "peci", "kemeja"),
]}
DEFAULT = "sari"


def get_character(cid: str | None) -> Character:
    return CHARACTERS.get(cid or "", CHARACTERS[DEFAULT])


def persona(c) -> str:
    """Tambahan prompt. Aturan wajib tetap di atasnya; ini hanya mengubah nama dan nada."""
    return (f"\nKARAKTER YANG DIBAWAKAN:\n- Namamu {c.name}, karakter host AI dari {c.origin}. "
            "Tetap jujur bahwa kamu AI kalau ditanya.\n"
            f"- {getattr(c, 'style', '') or 'Ramah, sopan, dan bersemangat, dengan bahasa Indonesia sehari-hari.'}\n- Jangan menirukan logat secara berlebihan atau menjadikan daerah bahan lelucon.\n")


# ---- alat gambar ----

def _mix(a, b, t: float):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


def _dark(c, t=0.2):
    return _mix(c, (30, 14, 20), t)


def _light(c, t=0.2):
    return _mix(c, (255, 255, 255), t)


def _curve(*pts, n: int = 28):
    """Kurva mulus (Catmull-Rom) melewati titik-titik, tertutup."""
    out, m = [], len(pts)
    for i in range(m):
        p0, p1, p2, p3 = pts[i - 1], pts[i], pts[(i + 1) % m], pts[(i + 2) % m]
        for k in range(n):
            t = k / n
            out.append(tuple(0.5 * (2 * p1[j] + (p2[j] - p0[j]) * t + (2 * p0[j] - 5 * p1[j] + 4 * p2[j] - p3[j]) * t * t
                                    + (3 * p1[j] - p0[j] - 3 * p2[j] + p3[j]) * t ** 3) for j in (0, 1)))
    return out


class _Pen:
    """ImageDraw dengan koordinat kanvas acuan."""

    def __init__(self, img: Image.Image, ox: float = 0, oy: float = 0):
        self.d, self.ox, self.oy = ImageDraw.Draw(img), ox, oy

    def _p(self, pts):
        return [((x - self.ox) * SS, (y - self.oy) * SS) for x, y in pts]

    def poly(self, pts, fill):
        self.d.polygon(self._p(pts), fill=fill)

    def blob(self, *pts, fill):
        self.poly(_curve(*pts), fill)

    def oval(self, x, y, rx, ry, fill):
        self.d.ellipse(self._p([(x - rx, y - ry), (x + rx, y + ry)]), fill=fill)

    def line(self, pts, fill, w):
        p = self._p(pts)
        self.d.line(p, fill=fill, width=int(w * SS), joint="curve")
        for x, y in (p[0], p[-1]):
            r = w * SS / 2
            self.d.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def _arc(x, y, rx, ry, a0, a1, n=24):
    return [(x + rx * math.cos(math.radians(a0 + (a1 - a0) * i / n)), y + ry * math.sin(math.radians(a0 + (a1 - a0) * i / n)))
            for i in range(n + 1)]


def _layer(tint=(0, 0, 0)) -> Image.Image:
    """Lapisan transparan. `tint`: warna dasar saat akan di-blur, supaya tepinya tidak menjadi abu-abu."""
    return Image.new("RGBA", (W * SS, H * SS), (*tint[:3], 0))


def _pattern(kind: str, ink) -> Image.Image:
    """Motif kain satu kanvas penuh, nanti dipotong mengikuti bentuk baju."""
    img = _layer()
    p = _Pen(img)
    if kind == "parang":  # barisan miring
        for k in range(-20, 34):
            x0 = k * 44
            p.line([(x0, H), (x0 + 560, 700)], _dark(ink, .35), 3)
            for j in range(13):
                x, y = x0 + 22 + j * 43, H - j * 44.6
                p.blob((x - 11, y + 7), (x, y - 13), (x + 11, y - 5), (x + 1, y + 11), fill=ink)
    elif kind == "kawung":  # empat kelopak
        for i in range(12):
            for j in range(9):
                x, y = 30 + i * 62 + (j % 2) * 31, 740 + j * 62
                for dx, dy in ((-12, -12), (12, 12)):
                    p.blob((x + dx - 9, y + dy - 9), (x + dx + 6, y + dy - 6), (x + dx + 9, y + dy + 9), (x + dx - 6, y + dy + 6), fill=ink)
                    p.blob((x + dx + 9, y - dy - 9), (x + dx + 6, y - dy + 6), (x + dx - 9, y - dy + 9), (x + dx - 6, y - dy - 6), fill=ink)
                p.oval(x, y, 3, 3, ink)
    elif kind == "lurik":
        for i in range(60):
            p.line([(i * 13, 700), (i * 13, H)], (*ink[:3], 255 if i % 3 else 120), 2.5 if i % 3 else 5)
    elif kind == "renda":
        for i in range(24):
            for j in range(18):
                x, y = i * 32 + (j % 2) * 16, 740 + j * 32
                for a in range(0, 360, 72):
                    p.oval(x + 6 * math.cos(math.radians(a)), y + 6 * math.sin(math.radians(a)), 3.4, 3.4, ink)
    return img


def _clip(over: Image.Image, shape: Image.Image) -> Image.Image:
    """Potong `over` mengikuti bentuk (alpha) `shape`."""
    a = np.minimum(np.asarray(over.getchannel("A")), np.asarray(shape.getchannel("A")))
    out = over.copy()
    out.putalpha(Image.fromarray(a))
    return out


RAISE = 42  # badan dinaikkan supaya leher tidak kepanjangan
TORSO = [(360, 770), (268, 790), (150, 838), (96, 930), (74, 1100), (64, 1360), (360, 1400), (656, 1360), (646, 1100),
         (624, 930), (570, 838), (452, 790)]


def _wear(img: Image.Image, c: Character) -> None:
    body = _layer()
    _Pen(body, 0, RAISE).blob(*TORSO, fill=c.outfit)
    if c.wear in ("batik", "kemeja", "surjan", "kebaya"):
        kind = {"batik": "parang", "kemeja": "kawung", "surjan": "lurik", "kebaya": "renda"}[c.wear]
        ink = (*(_light(c.outfit, .45) if c.wear == "kebaya" else c.accent), 235)
        body.alpha_composite(_clip(_pattern(kind, ink), body))
    # Bayangan lengan memberi bentuk pada badan.
    sh = _layer((20, 8, 16))
    s = _Pen(sh, 0, RAISE)
    for m in (1, -1):
        f = lambda x: 360 + (x - 360) * m  # noqa: E731
        s.blob((f(196), 985), (f(176), 1120), (f(170), 1360), (f(192), 1360), (f(200), 1130), fill=(20, 8, 16, 70))
    body.alpha_composite(_clip(sh.filter(ImageFilter.GaussianBlur(5 * SS)), body))
    img.alpha_composite(body)
    p = _Pen(img, 0, RAISE)
    skin, shade = c.skin, _dark(c.skin, .22)
    # Leher
    p.blob((304, 660), (416, 660), (416, 770), (440, 812), (360, 850), (280, 812), (304, 770), fill=skin)
    p.blob((303, 690), (417, 690), (410, 762), (360, 782), (310, 762), fill=shade)
    trim = _dark(c.outfit, .28)
    if c.wear == "kebaya":
        p.poly([(272, 792), (300, 782), (366, 958), (340, 976)], c.accent)
        p.poly([(448, 792), (420, 782), (354, 958), (380, 976)], c.accent)
        p.poly([(306, 798), (414, 798), (360, 946)], skin)
        sash = _layer()
        q = _Pen(sash, 0, RAISE)
        q.blob((40, 1110), (360, 1080), (680, 1110), (690, 1190), (360, 1168), (30, 1190), fill=c.accent)  # selendang
        q.line(_open([(40, 1124), (360, 1096), (680, 1124)]), (246, 210, 120), 4)
        img.alpha_composite(_clip(sash, body))
        p.oval(360, 966, 13, 13, (246, 210, 120))
        p.oval(360, 966, 6, 6, c.accent)
    elif c.wear in ("batik", "kemeja"):
        p.poly([(306, 800), (414, 800), (360, 900)], skin)
        col = _dark(c.outfit, .15)
        p.poly([(298, 780), (360, 902), (318, 944), (256, 806)], col)
        p.poly([(422, 780), (360, 902), (402, 944), (464, 806)], col)
        p.line([(360, 906), (360, 1340)], trim, 4)
        for y in (990, 1080, 1170, 1260):
            p.oval(372, y, 7, 7, _light(c.accent, .3))
    elif c.wear == "surjan":
        p.poly([(300, 782), (420, 782), (412, 838), (308, 838)], _dark(c.outfit, .3))
        p.line([(360, 838), (360, 1340)], trim, 5)
        for y in (812, 886, 970, 1054, 1138):
            p.oval(372, y, 7, 7, (232, 196, 110))
    elif c.wear == "blazer":
        p.poly([(296, 790), (424, 790), (400, 1080), (320, 1080)], c.accent)
        p.poly([(318, 800), (402, 800), (360, 868)], skin)
        for m in (1, -1):
            f = lambda x: 360 + (x - 360) * m  # noqa: E731
            p.poly([(f(300), 778), (f(250), 806), (f(222), 930), (f(268), 942), (f(256), 972), (f(358), 1160), (f(340), 1010)],
                   _light(c.outfit, .16))
            p.line([(f(222), 930), (f(268), 942), (f(256), 972), (f(358), 1160)], trim, 3)
        p.line([(360, 1160), (360, 1340)], trim, 4)
        p.oval(376, 1200, 9, 9, trim)


def _head_back(img: Image.Image, c: Character) -> None:
    p = _Pen(img)
    if c.head == "panjang":
        p.blob((360, 296), (212, 360), (182, 540), (188, 760), (160, 960), (252, 1010), (330, 880), (400, 880), (468, 1010),
               (560, 960), (532, 760), (538, 540), (508, 360), fill=c.hair)
    elif c.head == "bob":
        p.blob((360, 300), (218, 350), (188, 520), (184, 700), (248, 748), (360, 720), (472, 748), (536, 700), (532, 520),
               (502, 350), fill=c.hair)
    elif c.head == "sanggul":
        p.blob((360, 258), (278, 292), (252, 360), (468, 360), (442, 292), fill=_light(c.hair, .06))
        p.blob((360, 318), (232, 390), (220, 540), (250, 610), (470, 610), (500, 540), (488, 390), fill=c.hair)
    elif c.head in ("blangkon", "peci"):
        p.blob((360, 350), (232, 420), (226, 540), (244, 590), (476, 590), (494, 540), (488, 420), fill=c.hair)
    elif c.head == "hijab":
        p.blob((360, 268), (232, 320), (192, 480), (196, 660), (150, 860), (360, 900), (570, 860), (524, 660), (528, 480),
               (488, 320), fill=_dark(c.accent, .22))


BLUSH = (226, 96, 88)
FACE_SHAPE = [(360, 344), (262, 376), (233, 480), (240, 584), (276, 660), (326, 698), (394, 698), (444, 660), (480, 584),
              (487, 480), (458, 376)]


def _face(img: Image.Image, c: Character) -> None:
    p = _Pen(img)
    shade = _dark(c.skin, .16)
    if c.head != "hijab":
        for m in (1, -1):
            x = 360 - 130 * m
            p.oval(x, 528, 21, 36, c.skin)
            p.oval(x + 2 * m, 530, 11, 22, shade)
            if c.gender == "perempuan":
                p.oval(x - 3 * m, 570, 6, 6, (240, 200, 100))
                p.oval(x - 3 * m, 585, 4, 8, (240, 200, 100))
    p.blob(*FACE_SHAPE, fill=c.skin)
    # Rona pipi, halus.
    soft = _layer(BLUSH)
    s = _Pen(soft)
    blush = (*BLUSH, 70 if c.gender == "perempuan" else 30)
    s.oval(286, 592, 32, 20, blush)
    s.oval(434, 592, 32, 20, blush)
    face = _layer()
    _Pen(face).blob(*FACE_SHAPE, fill=(0, 0, 0, 255))
    img.alpha_composite(_clip(soft.filter(ImageFilter.GaussianBlur(9 * SS)), face))
    # Hidung
    p.line([(352, 572), (349, 584), (360, 590), (371, 584), (368, 572)], _dark(c.skin, .26), 3.4)


def _head_front(img: Image.Image, c: Character) -> None:
    p = _Pen(img)
    hi = _light(c.hair, .14)
    if c.head == "hijab":
        a = c.accent
        ring = _layer()
        r = _Pen(ring)
        r.blob((360, 262), (238, 306), (196, 460), (206, 630), (262, 742), (360, 790), (458, 742), (514, 630), (524, 460),
               (482, 306), fill=a)
        hole = _layer()
        _Pen(hole).blob((360, 362), (276, 392), (244, 486), (250, 584), (286, 656), (330, 688), (390, 688), (434, 656), (470, 584),
                        (476, 486), (444, 392), fill=(0, 0, 0, 255))
        alpha = np.asarray(ring.getchannel("A")).astype(np.int16) - np.asarray(hole.getchannel("A"))
        ring.putalpha(Image.fromarray(np.clip(alpha, 0, 255).astype(np.uint8)))
        # Kain menutup dada
        p.blob((262, 706), (196, 800), (138, 900), (196, 1010), (360, 1050), (540, 990), (576, 890), (520, 800), (458, 706),
               (360, 752), fill=a)
        p.blob((300, 760), (420, 760), (536, 900), (470, 1010), (330, 880), fill=_light(a, .1))
        img.alpha_composite(ring)
        for pts in ([(262, 720), (320, 800), (452, 900), (500, 972)], [(236, 780), (300, 880), (420, 990)],
                    [(470, 730), (430, 790), (352, 822)]):
            p.line(_open(pts), _dark(a, .24), 3.4)
        p.line(_open([(250, 420), (296, 372), (360, 352), (424, 372), (470, 420)]), _light(a, .22), 4)
        p.oval(438, 786, 9, 9, (244, 214, 140))
    elif c.head == "sanggul":
        p.blob((360, 316), (262, 344), (226, 440), (240, 482), (274, 420), (350, 384), (446, 420), (480, 482), (494, 440),
               (458, 344), fill=c.hair)
        p.line(_open([(300, 350), (350, 336), (420, 350)]), hi, 5)
        for x, y, r in ((476, 372, 23), (500, 414, 18)):  # kamboja
            for a in range(-90, 270, 72):
                ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
                p.oval(x + r * .72 * ca, y + r * .72 * sa, r * .56, r * .56, (255, 252, 244))
            p.oval(x, y, r * .42, r * .42, (250, 204, 70))
        for i, dx in enumerate((-46, -24, 0, 24, 46)):  # hiasan emas
            p.line([(360 + dx, 322 + abs(dx) * .12), (360 + dx * 1.25, 270 + abs(dx) * .5)], (226, 176, 70), 4)
            p.oval(360 + dx * 1.25, 266 + abs(dx) * .5, 8, 8, (246, 206, 104))
    elif c.head == "panjang":
        p.blob((372, 300), (262, 334), (216, 440), (208, 600), (236, 640), (250, 500), (330, 404), (392, 366), (452, 420),
               (478, 520), (486, 640), (512, 600), (506, 440), (468, 334), fill=c.hair)
        p.line(_open([(384, 318), (300, 360), (244, 460)]), hi, 6)
        p.line(_open([(410, 322), (470, 380), (494, 470)]), hi, 5)
    elif c.head == "bob":
        p.blob((350, 300), (256, 338), (212, 440), (206, 620), (238, 668), (252, 520), (274, 446), (360, 430), (462, 426),
               (474, 520), (484, 668), (514, 620), (508, 440), (464, 338), fill=c.hair)
        for x in (300, 348, 396, 434):
            p.line(_open([(350, 322), (x, 376), (x - 6, 424)]), hi, 4)
    elif c.head == "blangkon":
        cloth = _layer()
        q = _Pen(cloth)
        q.blob((360, 262), (262, 290), (218, 370), (222, 436), (290, 414), (360, 402), (430, 414), (498, 436), (502, 370),
               (458, 290), fill=c.outfit)
        cloth.alpha_composite(_clip(_blangkon_motif((*c.accent, 255)), cloth))
        img.alpha_composite(cloth)
        p.line(_open([(222, 434), (290, 412), (360, 400), (430, 412), (498, 434)]), _dark(c.outfit, .4), 9)
        p.line(_open([(292, 398), (346, 340), (428, 304)]), _dark(c.outfit, .45), 4)
        p.line(_open([(428, 398), (374, 340), (292, 304)]), _dark(c.outfit, .45), 4)
    elif c.head == "peci":
        p.poly(_curve((250, 306), (360, 288), (470, 306), (490, 412), (360, 396), (230, 412)), (26, 26, 34))
        p.blob((262, 306), (360, 290), (458, 306), (360, 322), fill=(52, 52, 64))
        p.line(_open([(232, 408), (300, 396), (360, 393), (420, 396), (488, 408)]), (60, 60, 74), 4)


def _blangkon_motif(ink) -> Image.Image:
    img = _layer()
    p = _Pen(img)
    for i in range(14):
        for j in range(8):
            x, y = 210 + i * 24 + (j % 2) * 12, 262 + j * 24
            p.oval(x, y, 6, 3.4, ink)
            p.oval(x, y, 2, 6, ink)
    return img


def _open(pts, n=16):
    """Kurva mulus terbuka."""
    ext = [pts[0], *pts, pts[-1]]
    out = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1:i + 3]
        for k in range(n + 1):
            t = k / n
            out.append(tuple(0.5 * (2 * p1[j] + (p2[j] - p0[j]) * t + (2 * p0[j] - 5 * p1[j] + 4 * p2[j] - p3[j]) * t * t
                                    + (3 * p1[j] - p0[j] - 3 * p2[j] + p3[j]) * t ** 3) for j in (0, 1)))
    return out


def _features(p: _Pen, c: Character, mouth: int, blink: bool) -> None:
    woman = c.gender == "perempuan"
    ink = (44, 26, 24)
    brow = _mix(c.hair, (60, 40, 34), .35)
    lift = 3 if mouth >= 3 else 0
    for m in (1, -1):
        f = lambda x: 360 + (x - 360) * m  # noqa: E731
        p.line(_open([(f(276), 466 - lift), (f(304), 452 - lift), (f(336), 461 - lift)]), brow, 6 if woman else 9)
        if blink:
            p.line(_open([(f(280), 516), (f(306), 526), (f(332), 516)]), ink, 5)
        else:
            p.blob((f(278), 514), (f(304), 493), (f(333), 512), (f(306), 530), fill=(255, 253, 250))
            p.oval(f(307), 511, 15, 17, (74, 44, 30))
            p.oval(f(307), 511, 8, 9, (18, 12, 14))
            p.oval(f(307) + 5, 505, 4.6, 4.6, (255, 255, 255))
            p.line(_open([(f(275), 515), (f(303), 492), (f(335), 511)]), ink, 5.5 if woman else 4)
        if woman:
            p.line([(f(277), 513), (f(266), 503)], ink, 4)
    lip = (196, 62, 74) if woman else _dark(_mix(c.skin, (190, 80, 76), .5), .08)
    y = 634
    if mouth == 0:
        p.blob((316, y - 9), (342, y - 7), (360, y - 3), (378, y - 7), (404, y - 9), (382, y + 11), (360, y + 16), (338, y + 11),
               fill=lip)
        p.line(_open([(312, y - 12), (336, y), (360, y + 4), (384, y), (408, y - 12)]), _dark(lip, .45), 3)
    else:
        w, h = (36, 37, 36, 34)[mouth - 1], (9, 16, 24, 32)[mouth - 1]
        p.blob((360 - w - 7, y - 7), (360 - 18, y - 12), (360, y - 8), (360 + 18, y - 12), (360 + w + 7, y - 7), (360 + 22, y + h + 8),
               (360, y + h + 12), (360 - 22, y + h + 8), fill=lip)
        p.blob((360 - w, y - 4), (360, y - 3), (360 + w, y - 4), (360 + 18, y + h), (360, y + h + 3), (360 - 18, y + h),
               fill=(98, 24, 34))
        if mouth >= 2:
            p.blob((360 - w + 9, y), (360, y - 1), (360 + w - 9, y), (360, y + 9), fill=(255, 252, 248))
        if mouth >= 3:
            p.oval(360, y + h - 3, 15, 6, (214, 92, 100))


@lru_cache(maxsize=2)
def _body(cid: str) -> Image.Image:
    c = CHARACTERS[cid]
    img = _layer()
    _head_back(img, c)
    _wear(img, c)
    _face(img, c)
    _head_front(img, c)
    return img


@lru_cache(maxsize=32)
def _sprite(cid: str, w: int, h: int, mouth: int, blink: bool) -> tuple[np.ndarray, np.ndarray]:
    """(warna x alpha, 255 - alpha) ukuran keluaran, siap ditempel cepat."""
    img = _body(cid).copy()
    patch = img.crop(tuple(v * SS for v in FACE))
    _features(_Pen(patch, FACE[0], FACE[1]), CHARACTERS[cid], mouth, blink)
    img.paste(patch, (FACE[0] * SS, FACE[1] * SS))
    a = np.asarray(img.resize((w, h), Image.LANCZOS)).astype(np.uint16)
    alpha = a[..., 3:4]
    return (a[..., :3] * alpha // 255).astype(np.uint8), (255 - alpha).astype(np.uint16)


@lru_cache(maxsize=8)
def _studio(cid: str, w: int, h: int) -> np.ndarray:
    """Latar toko sederhana: dinding, rak, dan lampu gantung, warnanya mengikuti karakter."""
    c = CHARACTERS[cid]
    img = Image.new("RGBA", (W * SS, H * SS), (*c.wall, 255))
    p = _Pen(img)
    deep = _dark(c.wall, .1)
    wood, woodd = (190, 142, 98), (158, 112, 74)
    p.poly([(0, 1010), (W, 1010), (W, H), (0, H)], deep)
    glow = _layer((255, 255, 255))
    _Pen(glow).oval(360, 470, 330, 380, (255, 255, 255, 120))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(70 * SS)))
    for y in (430, 690):
        for x0, x1 in ((0, 176), (544, W)):
            p.poly([(x0, y), (x1, y), (x1, y + 14), (x0, y + 14)], wood)
            p.poly([(x0, y + 14), (x1, y + 14), (x1, y + 20), (x0, y + 20)], woodd)
    tones = [c.accent, _light(c.outfit, .15), _light(c.accent, .45), _dark(c.outfit, .15)]
    for i, (x, y, bw, bh) in enumerate(((14, 430, 50, 84), (72, 430, 40, 58), (120, 430, 42, 96), (18, 690, 66, 60), (94, 690, 60, 104),
                                        (562, 430, 46, 92), (616, 430, 56, 62), (680, 430, 34, 88), (560, 690, 58, 70), (628, 690, 74, 100))):
        t = _mix(tones[i % 4], c.wall, .25)
        p.poly([(x, y - bh), (x + bw, y - bh), (x + bw, y), (x, y)], t)
        p.poly([(x + bw * .2, y - bh * .62), (x + bw * .8, y - bh * .62), (x + bw * .8, y - bh * .36), (x + bw * .2, y - bh * .36)], _light(t, .55))
    for x, y in ((96, 250), (624, 220)):
        p.line([(x, 0), (x, y)], (90, 70, 60), 3)
        p.blob((x, y - 14), (x - 44, y + 34), (x, y + 42), (x + 44, y + 34), fill=c.accent)
        p.oval(x, y + 42, 15, 9, (255, 240, 190))
    return np.asarray(img.convert("RGB").resize((w, h), Image.LANCZOS))


def render(cid: str, w: int, h: int, mouth: int = 0, blink: bool = False, dx: int = 0, dy: int = 0) -> np.ndarray:
    """Satu frame RGB. dx dan dy (piksel, dy >= 0) menggeser badan untuk gerak napas."""
    out = _studio(cid, w, h).copy()
    pre, inv = _sprite(cid, w, h, max(0, min(MOUTHS - 1, mouth)), blink)
    dy = max(0, dy)
    x0, x1 = max(0, dx), w + min(0, dx)
    dst = out[dy:h, x0:x1]
    src = pre[: h - dy, x0 - dx: x1 - dx]
    dst[:] = src + (dst * inv[: h - dy, x0 - dx: x1 - dx] // 255).astype(np.uint8)
    return out
