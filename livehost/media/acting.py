"""Gerak tubuh host: menghitung keadaan setiap sendi dari waktu ke waktu.

Tiap sendi punya tujuan dan pegas, jadi geraknya mulai dan berhenti pelan seperti otot, dan yang ringan (kepala) mendahului
yang berat (badan), lalu rambut menyusul. Tujuannya datang dari:
  - ucapan: anggukan, alis, dan tangan jatuh di suku kata yang ditekan (lihat lips.accents),
  - kehidupan kecil: napas, kedip, mata melompat, badan berganti posisi,
  - reaksi terhadap chat: membaca, mengangguk, tertawa, senang.
Kamera tidak pernah bergerak.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .lips import FPS
from .rig import Pose

GESTURES = {"notice": 2.4, "nod": 1.3, "laugh": 2.0, "happy": 2.2}  # lama reaksi (detik)
BLINK = (.4, .85, 1., .8, .45, .15)  # kelopak per gambar: menutup cepat, membuka lebih pelan
TICK = .02
MAX_CATCHUP = .4  # jeda lebih lama dari ini tidak dikejar


@dataclass(frozen=True)
class Manner:
    """Sifat gerak satu host, 1 = biasa. Diisi dari `motion` di host.json."""

    energy: float = 1  # besar gerak kepala dan badan
    tempo: float = 1  # cepat berganti posisi
    hands: float = 1
    smile: float = 1
    blink: float = 1  # makin besar makin sering


class Spring:
    """Pegas teredam kritis: menuju `goal` tanpa sentakan dan tanpa memantul."""

    __slots__ = ("x", "v", "w")

    def __init__(self, speed: float, x: float = 0):
        self.x, self.v, self.w = x, 0., speed

    def step(self, goal: float, dt: float) -> float:
        self.v += (self.w * self.w * (goal - self.x) - 2 * self.w * self.v) * dt
        self.x += self.v * dt
        return self.x


@dataclass
class Line:
    """Satu ucapan yang sedang dibawakan."""

    start: float
    duration: float
    lips: np.ndarray  # (bukaan, bentuk) per gambar
    accents: list[tuple[float, float]] = field(default_factory=list)
    who: str | None = None

    def mouth(self, now: float) -> tuple[float, float]:
        t = now - self.start
        i = t * FPS
        if not 0 <= t < self.duration or not len(self.lips):
            return 0., 0.
        a, b = (self.lips[min(len(self.lips) - 1, int(i) + k)] if int(i) + k < len(self.lips) else (0., 0.) for k in (0, 1))
        f = i - int(i)
        return tuple(float(u + (v - u) * f) for u, v in zip(a, b))


class Actor:
    """Satu host. `pose(now, ...)` boleh dipanggil dengan irama apa pun; geraknya dihitung tiap TICK detik."""

    def __init__(self, manner: Manner = Manner(), seed: int = 0):
        self.m, self.rng = manner, np.random.default_rng(seed)
        self.t: float | None = None
        s = dict(yaw=5.5, pitch=7.5, roll=4.2, lean=2.2, near=3.4, twist=2.6, shrug_l=6, shrug_r=6, hand_l=8.5, hand_r=8.5, reach=4,
                 brow=9, smile=4, hair_x=4.6, hair_y=5.2)
        self.s = {k: Spring(v) for k, v in s.items()}
        self.goal = {"yaw": 0., "pitch": 0., "roll": 0., "lean": 0., "twist": 0., "near": 0., "reach": 0.}
        self.look, self.look_until, self.eyes = (0., 0.), 0., (0., 0.)
        self.next_turn = self.next_shift = self.next_glance = 0.
        self.next_blink, self.blink_at = 1.2 + self.rng.random() * 2, -9.
        self.breath = self.rng.random() * 6
        self.beat = {"nod": -9., "hand": -9., "brow": -9.}
        self.power = dict.fromkeys(self.beat, 0.)
        self.beat_side, self.line_id, self.hit, self.count = 0, None, 0, 0

    # --- tujuan sendi ---

    def _speech(self, t: float, line: Line) -> None:
        if self.line_id != line.start:
            self.line_id, self.hit = line.start, 0
        u = t - line.start
        while self.hit < len(line.accents) and line.accents[self.hit][0] - .06 <= u:  # gerak badan sedikit mendahului bunyi
            at, power = line.accents[self.hit]
            self.hit += 1
            if u - at > .3:
                continue
            self.count += 1
            r = self.rng.random()
            if power > .3 or r < .45:
                self.beat["nod"], self.power["nod"] = t, .45 + .75 * power
            if t - self.beat["hand"] > .75 and (power > .5 or r < .28):
                self.beat["hand"], self.power["hand"] = t, .5 + .6 * power
                self.beat_side = int(self.rng.integers(0, 3))
            if t - self.beat["brow"] > 1.6 and power > .45 and self.rng.random() < .55:
                self.beat["brow"], self.power["brow"] = t, .5 + .5 * power
        if t >= self.next_turn:
            self.next_turn = t + self.rng.uniform(.8, 2.4) / self.m.tempo
            e = self.m.energy
            self.goal["yaw"] = float(np.clip(self.rng.normal(0, 3.4 * e), -8, 8))
            self.goal["roll"] = float(np.clip(self.rng.normal(0, 2.2 * e) + self.goal["yaw"] * .18, -5, 5))
            self.goal["pitch"] = float(self.rng.normal(.4, 1.5 * e))
            self.goal["near"] = float(self.rng.uniform(.10, .55) if self.rng.random() < .35 else self.rng.uniform(0, .20)) * e

    def _idle(self, t: float, partner: int) -> None:
        if t >= self.next_turn:
            self.next_turn = t + self.rng.uniform(1.6, 4.5) / self.m.tempo
            towards = partner * (6.5 if self.rng.random() < .75 else 2)
            self.goal["yaw"] = towards + float(self.rng.normal(0, 1.6))
            self.goal["roll"] = float(self.rng.normal(partner * -.8, 1.5))
            self.goal["pitch"] = float(self.rng.normal(.3, .9))
            self.goal["near"] = float(self.rng.uniform(0, .15))
            if partner and self.rng.random() < .4:  # mengiyakan rekannya
                self.beat["nod"], self.power["nod"] = t + .2, .7

    def _gaze(self, t: float, talking: bool, partner: int, reading: bool) -> None:
        if reading:
            self.look = (-.6, 1.) if math.sin(t * 5.3) > -.55 else (0., 1.)  # mata menyusuri baris chat
            self.look_until = t + .1
            return
        if t < self.look_until:
            return
        r = self.rng.random()
        if partner and not talking and r < .7:
            self.look, hold = (partner * 1., 0.), self.rng.uniform(.8, 2.2)
        elif t >= self.next_glance and r < .5:  # sesekali melirik layar chat atau samping
            self.look = ((0., 1.), (-.6, 1.), (-.45, 0.), (.45, 0.))[int(self.rng.integers(0, 4))]
            hold = self.rng.uniform(.25, .7)
            self.next_glance = t + self.rng.uniform(2.5, 6)
        else:
            self.look, hold = (0., 0.), self.rng.uniform(.9, 2.8)
        if math.dist(self.look, self.eyes) > .8 and self.rng.random() < .35:
            self.next_blink = min(self.next_blink, t)  # mata sering berkedip saat pandangan berpindah jauh
        self.look_until = t + hold

    def _tick(self, t: float, dt: float, line: Line | None, partner: int, moves) -> None:
        m, g, s = self.m, self.goal, self.s
        talking = line is not None
        if talking:
            self._speech(t, line)
        else:
            self._idle(t, partner)
        if t >= self.next_shift:  # berganti posisi duduk
            self.next_shift = t + self.rng.uniform(2.6, 7) / m.tempo
            g["lean"] = float(np.clip(self.rng.normal(0, 1.9 * m.energy), -3.4, 3.4))
            g["twist"] = float(np.clip(self.rng.normal(0, 4.4 * m.energy), -8, 8))
            g["reach"] = float(self.rng.normal(0, .035 * m.hands))

        near, pitch, roll, yaw, smile, brow, up = g["near"], g["pitch"], g["roll"], g["yaw"], .12 * m.smile, 0., 0.
        lift = reading = 0.
        for kind, t0 in moves:
            u = t - t0
            if not 0 < u < GESTURES[kind]:
                continue
            fade = min(1, u / .25, (GESTURES[kind] - u) / .5)
            if kind == "notice":  # mendekat, kepala menunduk membaca chat
                near, pitch, yaw = max(near, .95 * fade), pitch + 5.5 * fade, yaw * .3 - 3.5 * fade
                brow, reading = brow + .5 * fade, u < GESTURES[kind] * .6
            elif kind == "nod":
                pitch += 6 * fade * (.5 - .5 * math.cos(2 * math.pi * u / .52))
                smile += .25 * fade
            elif kind == "laugh":  # bahu berguncang, kepala sedikit ke belakang
                pitch += -4 * fade + 1.8 * fade * math.sin(2 * math.pi * 4.4 * u)
                up += fade * (.035 + .045 * math.sin(2 * math.pi * 4.4 * u))
                roll, smile, near = roll + 3 * fade, smile + .9 * fade, near + .2 * fade
            else:  # happy: memiringkan kepala, tangan terangkat
                roll, smile, near = roll - 4 * fade, smile + .7 * fade, max(near, .5 * fade)
                lift, brow = lift + .10 * fade, brow + .5 * fade

        def pulse(name, rise, fall):
            u = t - self.beat[name]
            return 0. if u < 0 or u > rise + fall else self.power[name] * (math.sin(u / rise * math.pi / 2) if u < rise else math.cos((u - rise) / fall * math.pi / 2) ** 2)

        nod = pulse("nod", .10, .34)
        hand = pulse("hand", .20, .55) * m.hands
        brow += pulse("brow", .12, .6) * .9
        pitch += nod * 4.6 * m.energy
        up += nod * -.004
        lift += hand * .115
        left, right = ((1, 1), (1, .55), (.55, 1))[self.beat_side]
        slow = math.sin(t * .61) * .6 + math.sin(t * .37 + 2) * .4  # badan manusia tidak pernah benar-benar diam
        self._gaze(t, talking, partner, bool(reading))
        self.eyes = self.look
        # kepala ikut sedikit ke arah pandang
        s["yaw"].step(yaw + self.look[0] * 1.6 + slow * .7, dt)
        s["pitch"].step(pitch + self.look[1] * 1.2 + math.sin(t * .83) * .35, dt)
        s["roll"].step(roll + slow * .4, dt)
        s["lean"].step(g["lean"] + s["yaw"].x * .11 + slow * .5, dt)
        s["twist"].step(g["twist"] + s["yaw"].x * .35, dt)
        s["near"].step(near, dt)
        s["shrug_l"].step(up + hand * .030 * left, dt)
        s["shrug_r"].step(up + hand * .030 * right, dt)
        s["hand_l"].step(lift * left, dt)
        s["hand_r"].step(lift * right, dt)
        s["reach"].step(g["reach"] + hand * .03 * (right - left), dt)
        s["brow"].step(brow, dt)
        s["smile"].step(min(smile, 1.) * (.75 if talking else 1), dt)
        # rambut tertinggal dari kepala, lalu menyusul
        s["hair_x"].step(-.020 * s["yaw"].v / 5 - .012 * s["roll"].v / 5, dt)
        s["hair_y"].step(-.010 * s["pitch"].v / 8, dt)
        self.breath += dt * 2 * math.pi * (.30 if talking else .23)

        if t >= self.next_blink:
            self.blink_at = t
            double = self.rng.random() < .12
            self.next_blink = t + (.36 if double else float(np.clip(self.rng.lognormal(1.05, .45), 1.2, 7)) / m.blink)

    def pose(self, now: float, line: Line | None = None, partner: int = 0, moves=()) -> Pose:
        """`line`: ucapan yang sedang dibawakan host ini. `partner`: arah rekan yang sedang bicara, -1 kiri, 1 kanan, 0 tidak ada.
        `moves`: reaksi yang sedang berjalan, (jenis, waktu mulai)."""
        if self.t is None or now - self.t > MAX_CATCHUP or now < self.t - .001:
            if self.t is not None:
                gap = now - self.t
                self.next_blink, self.next_turn, self.next_shift, self.look_until, self.next_glance = (
                    v + gap for v in (self.next_blink, self.next_turn, self.next_shift, self.look_until, self.next_glance))
                self.beat = dict.fromkeys(self.beat, now - 9)
            else:
                self.next_turn = now
                self.next_shift, self.next_blink, self.next_glance = now + 1, now + self.next_blink, now + 2
            self.t = now
        while now - self.t >= TICK:
            self.t += TICK
            self._tick(self.t, TICK, line if line and line.start <= self.t < line.start + line.duration else None, partner, moves)
        s = {k: v.x for k, v in self.s.items()}
        opened, wide = line.mouth(now) if line else (0., 0.)
        f = (now - self.blink_at) * FPS
        lid = BLINK[int(f)] if 0 <= f < len(BLINK) else 0.
        b = math.sin(self.breath)
        return Pose(open=opened, wide=wide, gaze=self.eyes, lid=lid, yaw=s["yaw"], pitch=s["pitch"], roll=s["roll"], lean=s["lean"],
                    near=max(0., s["near"]), twist=s["twist"], breath=.5 + .5 * b, shrug=(s["shrug_l"], s["shrug_r"]),
                    hands=tuple(min(.18, max(0., s[n])) for n in ("hand_l", "hand_r")), reach=s["reach"], brow=s["brow"], smile=max(0., s["smile"]),
                    hair=(float(np.clip(s["hair_x"], -.06, .06)), float(np.clip(s["hair_y"], -.04, .04))))
