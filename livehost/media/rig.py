"""Kerangka tulang untuk foto host: badan digerakkan sendi, bukan gambarnya yang digeser. Tanpa GPU.

Foto dianggap kulit di atas kerangka: pinggang -> dada -> leher -> kepala, ditambah bahu, lengan, tangan, rambut, dan
otot wajah (alis, sudut bibir, rahang). Tiap frame:
  1. sendi diputar dan digeser sesuai `Pose`,
  2. jaring titik di atas foto ikut ditarik tulang terdekatnya (bobot halus, jadi lengan selalu menyambung ke badan),
  3. foto digambar ulang mengikuti jaring itu. Meja dan studio tidak ikut bergerak: kameranya diam.

Bentuk mulut dan arah mata adalah gambar jadi dari tools/make_host_rig.py, dipilih per frame. Tidak ada rekaman yang diputar.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

HOSTS = Path(__file__).parent / "hosts"
W, H = 720, 1280  # kanvas foto host
CELL = 8  # jarak titik jaring (piksel foto)
# Isi mouth.webp dan eyes.webp; sama dengan tools/make_host_rig.py
OPEN = (0, 1.5, 3.0, 4.6, 6.2, 7.8)  # bukaan mulut, persen tinggi wajah
WIDE = (-1.0, 0.0, 1.0)  # mengerucut (o, u), biasa, melebar (i, e)
GAZE = ((-1, 0), (-.45, 0), (.45, 0), (1, 0), (-.6, 1), (0, 1))  # arah pandang yang digambar; (0, 0) = foto asli
LIDS = (.4, .75, 1.0)  # kelopak turun


@dataclass
class Pose:
    """Keadaan sendi satu host. Nol semua = foto aslinya. Sudut dalam derajat, sisanya bagian dari lebar wajah."""

    open: float = 0  # bukaan mulut, 0..7,8
    wide: float = 0  # bentuk bibir, -1 mengerucut .. 1 melebar
    gaze: tuple[float, float] = (0, 0)  # x kanan layar, y ke bawah
    lid: float = 0  # 0 terbuka .. 1 tertutup
    yaw: float = 0  # menoleh, + ke kanan layar
    pitch: float = 0  # + menunduk
    roll: float = 0  # memiringkan kepala, + ke kanan layar
    lean: float = 0  # badan condong ke samping
    near: float = 0  # badan maju ke meja, 0..1
    twist: float = 0  # bahu berputar
    breath: float = 0  # 0..1
    shrug: tuple[float, float] = (0, 0)  # bahu kiri dan kanan layar naik
    hands: tuple[float, float] = (0, 0)  # tangan terangkat dari meja
    reach: float = 0  # tangan bergeser ke samping
    brow: float = 0  # alis naik, -1..1
    smile: float = 0  # 0..1
    hair: tuple[float, float] = (0, 0)  # ayunan ujung rambut atau hijab


def _step(a: float, b: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


class Rig:
    """Kerangka satu host pada satu ukuran keluaran."""

    def __init__(self, cid: str):
        d = json.loads((HOSTS / cid / "host.json").read_text(encoding="utf-8"))
        r = d["rig"]
        self.mouth_box, self.eye_box = d["mouth"], d["eyes"]
        self.img = {n: np.array(Image.open(HOSTS / cid / f"{n}.webp").convert("RGBA")) for n in ("cut", "mouth", "eyes")}
        self.eye = np.array(d["head"][:2], np.float32)
        fw = self.fw = float(d["head"][2])
        chin, nose = np.float32(r["chin"]), np.float32(r["nose"])
        sh, el, wr = (np.float32(r[k]) for k in ("shoulder", "elbow", "wrist"))
        self.table = float(r["bottom"]) - fw * .30  # tepi belakang meja: sedikit di atas ujung tangan
        self.base = self.table + fw * .06  # siku bertumpu di sini dan tidak bergeser
        neck = np.float32([(chin[0] + sh[:, 0].mean()) / 2, chin[1] * .45 + sh[:, 1].mean() * .55])
        self.neck, self.face_h = neck, float(np.hypot(*(chin - np.float32(r["brow"])))) * 1.45

        self.nx, self.ny = W // CELL + 1, H // CELL + 1
        x, y = np.meshgrid(np.arange(self.nx, dtype=np.float32) * CELL, np.arange(self.ny, dtype=np.float32) * CELL)
        self.x, self.y = x, y
        cx = float(self.eye[0])
        shy = float(sh[:, 1].mean())

        # --- bobot kulit terhadap tulang ---
        up = _step(self.base, shy + fw * .1, y)  # 0 di meja, 1 di bahu
        self.torso = up
        side = np.abs(x - cx) / fw
        throat = 1 - _step(chin[1] - fw * .12, neck[1] + fw * .16, y)  # kulit leher berhenti di kerah
        tips = np.where(x < cx, *(float(t) for t in r.get("hair", (chin[1] + fw * .5,) * 2)))
        root = chin[1] - fw * .35
        strands = 1 - _step(0, 1, (y - root) / np.maximum(tips - root, 1))  # rambut panjang jatuh di dada: makin ke ujung makin ikut badan
        out = _step(.38, .56, side)
        soft = lambda a, k: cv2.GaussianBlur(a, (0, 0), fw * k / CELL)  # tanpa tepi tajam, kulit tidak terlipat
        self.head = soft(throat * (1 - out) + strands * out, .06)
        top = _step(self.eye[1] - fw * .2, tips, y) * out
        self.hair = soft(top * (1 - _step(tips - fw * .1, tips + fw * .45, y)), .12)  # paling berayun mendekati ujung

        # Kepala sebagai bola: titik yang lebih dekat ke kamera bergeser lebih jauh saat menoleh.
        mid = (self.eye[1] + chin[1]) / 2
        rr = ((x - cx) / (fw * .60)) ** 2 + ((y - mid) / (fw * .92)) ** 2
        ball = np.sqrt(np.clip(1 - rr, 0, 1))
        ball = cv2.GaussianBlur(ball, (0, 0), 1.6)
        tip = np.exp(-(((x - nose[0]) / (fw * .13)) ** 2 + ((y - nose[1]) / (fw * .16)) ** 2))
        self.depth = ball + .16 * tip
        self.chest = np.cos(np.clip(np.abs(x - neck[0]) / (fw * 1.4), 0, 1) * math.pi / 2) * up

        def near(p, rx, ry):
            return np.exp(-(((x - p[0]) / (fw * rx)) ** 2 + ((y - p[1]) / (fw * ry)) ** 2))

        order = np.argsort(sh[:, 0])
        sh, el, wr = sh[order], el[order], wr[order]
        self.shoulder = [near(p, .50, .62) * (1 - self.head) for p in sh]
        self.ribs = near((neck[0], shy + fw * .55), .9, .7)
        self.arms = []
        clasped = np.hypot(*(wr[0] - wr[1])) < fw * .9
        for i in (0, 1):
            # dari siku (0) ke tangan (1): siku tetap di meja, tangan yang terangkat
            v = (wr.mean(0) if clasped else wr[i]) - el[i]
            s = ((x - el[i][0]) * v[0] + (y - el[i][1]) * v[1]) / (v @ v)
            far = ((x - el[i][0]) * v[1] - (y - el[i][1]) * v[0]) / np.hypot(*v) * (1 if v[0] > 0 else -1)  # + di atas lengan
            self.arms.append(_step(.12, .95, s) * (1 - _step(fw * .20, fw * 1.05, far)) * (1 - _step(fw * .26, fw * .80, -far)))
        both, most = np.maximum(sum(self.arms), 1e-6), np.maximum(*self.arms)
        self.arms = [a / both * most for a in self.arms]

        lips = np.float32(r["lips"]).reshape(2, 2)
        my = lips[:, 1].mean()
        self.jaw = near((lips[:, 0].mean(), chin[1] - fw * .02), .34, .20) * _step(my - fw * .01, my + fw * .07, y)
        brow_y = r["brow"][1]
        self.brow = np.exp(-((y - brow_y + fw * .03) / (fw * .085)) ** 2) * (1 - _step(.36, .52, side)) * _step(self.eye[1] - fw * .06, self.eye[1] - fw * .13, y)
        lo, hi = sorted(lips.tolist())
        self.corner = near(hi, .13, .11) - near(lo, .13, .11), near(hi, .13, .11) + near(lo, .13, .11)
        self.cheek = near((cx - fw * .27, self.eye[1] + fw * .33), .17, .13) + near((cx + fw * .27, self.eye[1] + fw * .33), .17, .13)
        self.at = int(self.eye[1] / CELL), int(self.eye[0] / CELL)
        ink = self.img["cut"][..., 3] > 0
        cols, rows = np.nonzero(ink.any(0))[0], np.nonzero(ink.any(1))[0]
        room = fw * .30  # ruang gerak
        self.reach_x = cols[0] - room, cols[-1] + room
        self.reach_y = rows[0] - room, rows[-1] + 4
        self._scaled: dict[float, tuple] = {}

    # --- sendi -> jaring ---

    def skin(self, p: Pose) -> tuple[np.ndarray, np.ndarray]:
        """Letak baru setiap titik jaring."""
        fw, x, y, cx, rad = self.fw, self.x, self.y, float(self.eye[0]), math.pi / 180
        dx, dy = np.zeros_like(x), np.zeros_like(y)
        # wajah
        if p.brow:
            dy -= p.brow * fw * .040 * self.brow
        if p.smile:
            dx += p.smile * fw * .018 * self.corner[0]
            dy -= p.smile * fw * (.016 * self.corner[1] + .010 * self.cheek)
        jaw = p.open - OPEN[self._level(p.open)]
        if jaw:
            dy += jaw / 100 * self.face_h * self.jaw
        # kepala menoleh dan menunduk: bola berputar, lehernya ikut terseret sedikit
        sy, sp = math.sin(p.yaw * rad), math.sin(p.pitch * rad)
        dx += self.head * fw * sy * (.52 * self.depth + .10)
        dy += self.head * fw * sp * (.55 * self.depth + .12)
        dx += (math.cos(p.yaw * rad) - 1) * (x - cx) * self.head * .6
        # rambut menyusul
        dx += p.hair[0] * fw * self.hair
        dy += p.hair[1] * fw * self.hair
        # kepala miring di pangkal leher
        if p.roll:
            a = p.roll * rad * self.head
            qx, qy = x + dx - self.neck[0], y + dy - self.neck[1]
            c, s = np.cos(a), np.sin(a)
            dx, dy = qx * c - qy * s + self.neck[0] - x, qx * s + qy * c + self.neck[1] - y
        # napas dan bahu
        b = p.breath
        dy -= b * fw * (.020 * self.torso + .012 * self.ribs)
        dx += b * fw * .012 * self.ribs * np.sign(x - self.neck[0]) * np.minimum(np.abs(x - self.neck[0]) / fw, 1)
        for lift, w in zip(p.shrug, self.shoulder):
            if lift:
                dy -= lift * fw * w
        if p.twist:
            t = math.sin(p.twist * rad)
            dx += fw * t * (.75 * self.chest + .25 * self.torso)
            dy += fw * t * .22 * np.clip((x - self.neck[0]) / (fw * 1.1), -1, 1) * self.torso * (1 - self.head)
        # badan condong dari pinggang
        if p.lean:
            a = p.lean * rad * self.torso
            qx, qy = x + dx - self.neck[0], y + dy - self.base
            c, s = np.cos(a), np.sin(a)
            dx, dy = qx * c - qy * s + self.neck[0] - x, qx * s + qy * c + self.base - y
        # maju ke meja: bagian atas badan mendekat ke kamera, jadi membesar dan sedikit turun; siku tetap di meja
        if p.near:
            k = p.near * self.torso ** 1.5
            dx += (x + dx - cx) * .12 * k
            dy += (y + dy - self.eye[1]) * .12 * k + fw * .10 * k
        for lift, w in zip(p.hands, self.arms):
            if lift or p.reach:
                dy -= lift * fw * w
                dx += p.reach * fw * w
        return dx, dy

    def _inverse(self, dx: np.ndarray, dy: np.ndarray) -> np.ndarray:
        """Titik foto mana yang tampil di tiap titik jaring layar (iterasi titik tetap)."""
        d = np.dstack([dx, dy]).astype(np.float32)
        gx, gy = np.meshgrid(np.arange(self.nx, dtype=np.float32), np.arange(self.ny, dtype=np.float32))
        s = d
        for _ in range(4):
            s = cv2.remap(d, gx - s[..., 0] / CELL, gy - s[..., 1] / CELL, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        return np.dstack([self.x - s[..., 0], self.y - s[..., 1]])

    # --- gambar ---

    @staticmethod
    def _level(v: float) -> int:
        return min(range(len(OPEN)), key=lambda i: abs(OPEN[i] - v))

    def warm(self, k: float, light) -> tuple:
        """Foto dan potongan wajah pada skala `k`, warna sudah dikali transparansinya."""
        key = round(k, 4)
        if key in self._scaled:
            return self._scaled[key]
        rows, cols = len(OPEN), len(WIDE)

        def fit(im, size, tint=True):
            a = im.astype(np.float32)
            if tint:
                a[..., :3] = np.minimum(a[..., :3] * light, 255)
            a[..., :3] *= a[..., 3:] / 255
            a = cv2.resize(a, size, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
            return np.clip(a + .5, 0, 255).astype(np.uint8)

        def spot(box):  # sudut kiri atas dibulatkan; ukuran mengikuti skala
            return round(box[0] * k), round(box[1] * k), max(1, round((box[2] - box[0]) * k)), max(1, round((box[3] - box[1]) * k))

        base = fit(self.img["cut"], (round(W * k), round(H * k)))
        mx, my, mw, mh = spot(self.mouth_box)
        ex, ey, ew, eh = spot(self.eye_box)
        m, e = self.img["mouth"], self.img["eyes"]
        sh, sw = m.shape[0] // rows, m.shape[1] // cols
        mouths = [[fit(m[r * sh:(r + 1) * sh, c * sw:(c + 1) * sw], (mw, mh)) for c in range(cols)] for r in range(rows)]
        n = len(GAZE) + len(LIDS)
        sw = e.shape[1] // n
        eyes = [fit(e[:, i * sw:(i + 1) * sw], (ew, eh)) for i in range(n)]
        if len(self._scaled) >= 4:
            self._scaled.pop(next(iter(self._scaled)))
        self._scaled[key] = base, (mx, my, mouths), (ex, ey, eyes)
        return self._scaled[key]

    def draw(self, p: Pose, w: int, h: int, k: float, ox: float, oy: float, light) -> tuple[np.ndarray, int, int, int, int]:
        """(gambar warna x alpha, x0, y0, x1, y1) di layar w x h. Foto berskala k dengan sudut kiri atas di (ox, oy)."""
        base, (mx, my, mouths), (ex, ey, eyes) = self.warm(k, light)

        def put(part, px, py):
            hh, ww = part.shape[:2]
            dst = img[py:py + hh, px:px + ww]
            part = part[:dst.shape[0], :dst.shape[1]]
            inv = cv2.cvtColor(255 - part[..., 3], cv2.COLOR_GRAY2BGRA)
            inv[..., 3] = 0  # transparansi foto tidak berubah
            keep = dst[..., 3].copy()
            cv2.add(part, cv2.multiply(dst, inv, scale=1 / 255), dst)
            dst[..., 3] = keep

        img = base
        lvl, col = self._level(p.open), min(range(3), key=lambda i: abs(WIDE[i] - p.wide))
        lid = next((i for i in reversed(range(len(LIDS))) if p.lid >= LIDS[i] - .15), None)
        look = min(range(-1, len(GAZE)), key=lambda i: math.dist(GAZE[i] if i >= 0 else (0, 0), p.gaze))
        if lvl or col != 1 or lid is not None or look >= 0:
            img = base.copy()
            if lvl or col != 1:
                put(mouths[lvl][col], mx, my)
            if lid is not None:
                put(eyes[len(GAZE) + lid], ex, ey)
            elif look >= 0:
                put(eyes[look], ex, ey)

        dx, dy = self.skin(p)
        back = self._inverse(dx, dy) * k
        # Hanya kotak yang berisi badan; ruang gerak di kiri, kanan, dan atas.
        x0, x1 = max(0, math.floor(ox + self.reach_x[0] * k)), min(w, math.ceil(ox + self.reach_x[1] * k))
        y0, y1 = max(0, math.floor(oy + self.reach_y[0] * k)), min(h, math.ceil(oy + self.reach_y[1] * k))
        # jaring -> koordinat foto tiap piksel layar
        s = 1 / (k * CELL)
        m = np.array([[s, 0, (x0 - ox) * s], [0, s, (y0 - oy) * s]], np.float64)
        grid = cv2.warpAffine(back, m, (x1 - x0, y1 - y0), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
        out = cv2.remap(img, grid, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
        # Wajah digambar lebih tajam: di situlah mata penonton
        cx, fw = ox + (self.eye[0] + dx[self.at]) * k - x0, self.fw * k
        fx0, fx1 = max(0, int(cx - fw * .62)), min(x1 - x0, int(cx + fw * .62))
        ey = oy + (self.eye[1] + dy[self.at]) * k - y0
        fy0, fy1 = max(0, int(ey - fw * .45)), min(y1 - y0, int(ey + fw * 1.05))
        if fx1 > fx0 and fy1 > fy0:
            out[fy0:fy1, fx0:fx1] = cv2.remap(img, grid[fy0:fy1, fx0:fx1], None, cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT)
        return out, x0, y0, x1, y1


@lru_cache(maxsize=4)
def load(cid: str) -> Rig:
    return Rig(cid)
