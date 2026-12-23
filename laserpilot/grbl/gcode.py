"""Plan -> G-code dla GRBL 1.1 w trybie lasera.

M4 (moc dynamiczna): sterownik zmniejsza moc przy zwalnianiu i wyłącza laser na postoju.
M3 (stała moc): laser świeci także na postoju, więc każde zadanie i każde przerwanie musi go wyłączyć.
Przejazdy G0 dostają zawsze S0. Dzięki temu nie wypalają nawet przy wyłączonym trybie lasera ($32=0).
"""
from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from ..core.devices import Device
from ..core.job import JobError, JobOptions, z_depth, z_moves
from ..core.model import Cut
from ..core.planner import Op, Plan
from ..i18n import tr

MAX_RUN = 25.0                           # najdłuższy rozbieg przy grawerowaniu [mm]


def _n(um: int) -> str:
    s = f"{um / 1000:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


class _Writer:
    def __init__(self, dev: Device, opt: JobOptions):
        self.dev, self.opt = dev, opt
        self.out: list[bytes] = []
        self.x = self.y = self.g = self.f = self.s = None
        self.mode, self.air = "M5", False
        self.z = 0                                           # o ile przesunęliśmy oś Z od początku zadania [µm]
        k = dev.rotary_scale()
        self.rot = np.array([k if dev.rotary_axis == "x" else 1.0,
                             k if dev.rotary_axis == "y" else 1.0]) if dev.rotary else np.ones(2)
        self.rel = opt.start_from != "absolute" and opt.anchor is not None
        self.known = not self.rel or opt.at is not None      # znamy położenie na stole
        self.off = np.array(dev.to_machine(*opt.anchor), float) if self.rel else np.zeros(2)
        corner = np.array([dev.grbl_x0, dev.grbl_y0], float)
        self.at = corner + (opt.at if self.rel and self.known else 0.0) if self.known else np.zeros(2)
        # granice stołu na rozbieg; bez bazowania pozycja na stole jest nieznana
        self.lim = None
        if self.known and (dev.bounded or not self.rel):
            self.lim = [(round(c * 1000), round((c + w) * 1000)) for c, w in zip(corner, (dev.width, dev.height))]
            if dev.rotary:
                self.lim["xy".index(dev.rotary_axis)] = (-10 ** 9, 10 ** 9)

    def add(self, *lines: str) -> None:
        self.out += [(t + "\n").encode("ascii") for t in lines]

    def pts(self, a) -> np.ndarray:
        q = np.asarray(a, float).copy()
        if self.dev.origin_right:
            q[:, 0] = self.dev.width - q[:, 0]
        if self.dev.origin_front:
            q[:, 1] = self.dev.height - q[:, 1]
        return np.round(((q - self.off) * self.rot + self.at) * 1000).astype(np.int64)

    # ------------------------------------------------------------ ruchy
    def go(self, x: int, y: int, g: int, s: int, f: int = 0) -> None:
        if x == self.x and y == self.y:
            return
        t = "" if g == self.g else f"G{g}"
        if x != self.x:
            t += "X" + _n(x)
        if y != self.y:
            t += "Y" + _n(y)
        if s != self.s:
            t += f"S{s}"
        if g and f != self.f:
            t += f"F{f}"
            self.f = f
        self.x, self.y, self.g, self.s = x, y, g, s
        self.out.append((t + "\n").encode("ascii"))

    def level(self, pct: float) -> int:
        """Procent mocy -> wartość S. Niezerowa moc nigdy nie znika przez zaokrąglenie."""
        top = max(1.0, self.dev.grbl_smax)
        return 0 if pct <= 0 or self.opt.moves_only else max(1, round(min(100.0, pct) / 100 * top))

    def setup(self, op: Op) -> None:
        mode = "M5" if self.opt.moves_only else "M3" if op.cut.const_power else "M4"
        if mode != self.mode:
            self.add(mode + "S0")
            self.mode, self.s = mode, 0
        air = op.cut.air and not self.opt.moves_only and self.dev.grbl_air in ("M7", "M8")
        if air != self.air:
            self.add(self.dev.grbl_air if air else "M9")
            self.air = air

    def move_z(self, depth: float) -> None:
        """Ruch względny osi Z z mocą 0, więc nie trzeba znać jej położenia na maszynie."""
        z = round(self.dev.z_machine(depth) * 1000)
        if z != self.z:
            self.f = max(1, round(self.dev.z_speed * 60))
            self.add(f"G91G1Z{_n(z - self.z)}S0F{self.f}", "G90")
            self.z, self.g, self.s = z, 1, 0

    def finish(self, home) -> None:
        self.add("M5S0")
        self.s, self.mode = 0, "M5"
        self.move_z(0.0)                                     # wraca na wysokość z początku zadania
        if self.air:
            self.add("M9")
        if home is not None:
            self.go(int(home[0]), int(home[1]), 0, 0)

    # ------------------------------------------------------------ operacje
    def vector(self, op: Op) -> None:
        c = op.cut
        s, f = self.level(c.max_power * op.power_scale if c.laser1 else 0), max(1, round(c.speed * 60))
        hold = c.const_power and s > 0
        for q in op.polys:
            m = self.pts(q).tolist()
            self.go(*m[0], 0, 0)
            if hold and c.on_delay > 0:                 # przepalenie: ma sens tylko przy stałej mocy
                self.add(f"G1S{s}F{f}", f"G4P{c.on_delay / 1000:g}")
                self.g, self.s, self.f = 1, s, f
            for x, y in m[1:]:
                self.go(x, y, 1, s, f)
            if hold and c.off_delay > 0:
                self.add(f"G4P{c.off_delay / 1000:g}")
            if hold:                                    # laser gaśnie, zanim głowica zacznie zwalniać do przejazdu
                self.add("S0")
                self.s = 0

    def scan(self, op: Op) -> None:
        c = op.cut
        ax = 0 if op.kind == "hscan" else 1
        shift = self.dev.scan_offset(c.speed) / 2 if c.bidir else 0.0
        f = max(1, round(c.speed * 60))
        run = round(min(MAX_RUN, c.speed ** 2 / (2 * max(1.0, self.dev.acc_scan))) * 1000)
        one = self.level(c.max_power * op.power_scale if c.laser1 else 0)
        for r in op.rows:
            e = r.e
            if shift:
                e = e + (shift if e[-1] > e[0] else -shift)
            a = np.empty((len(e), 2))
            a[:, ax], a[:, 1 - ax] = e, r.c
            m = self.pts(a)
            on = np.asarray(r.on, float)
            s = np.array([self.level(v) for v in on]) if op.gray else np.where(on > 0, one, 0)
            lit = np.nonzero(s)[0]
            if not len(lit):
                if not self.opt.moves_only:
                    continue
                lit = np.array([0, len(s) - 1])
            s, k = s[lit[0]:lit[-1] + 1], m[lit[0]:lit[-1] + 2, ax]
            d = 1 if k[-1] >= k[0] else -1
            lead, tail = int(k[0]) - d * run, int(k[-1]) + d * run
            if self.lim:
                lo, hi = self.lim[ax]
                lead, tail = min(max(lead, lo), hi), min(max(tail, lo), hi)
                if (int(k[0]) - lead) * d < 0:          # sam wzór wystaje, rozbiegu nie ma gdzie zrobić
                    lead = int(k[0])
                if (tail - int(k[-1])) * d < 0:
                    tail = int(k[-1])
            y = int(m[0, 1 - ax])
            ends, pw = np.concatenate([k, [tail]]).tolist(), [0, *s.tolist(), 0]

            def to(v, g, p):
                self.go(*((v, y) if ax == 0 else (y, v)), g, p, f)
            to(lead, 0, 0)
            for i, v in enumerate(ends):                # sąsiednie odcinki o tej samej mocy łączą się w jeden
                if i + 1 == len(ends) or pw[i + 1] != pw[i]:
                    to(int(v), 1, pw[i])


def build_job(plan: Plan, dev: Device, opt: JobOptions | None = None) -> list[bytes]:
    """Kompletne zadanie jako lista linii G-code."""
    opt = opt or JobOptions()
    if not plan.ops:
        raise JobError(tr("Brak elementów do wycięcia (sprawdź warstwy i ich opcję Wyjście)."))
    for o in plan.ops:
        if not (o.cut.speed > 0 and math.isfinite(o.cut.speed)):
            raise JobError(tr("Warstwa {a}: prędkość musi być większa od zera.", a=o.name))
    zz = z_moves(plan, dev, opt)
    w = _Writer(dev, opt)
    b = plan.bbox()
    m = w.pts([[b[0], b[1]], [b[2], b[3]]])
    if opt.check_bounds and opt.start_from == "absolute":
        lo, hi = m.min(axis=0), m.max(axis=0)
        if any(lo[i] < w.lim[i][0] - 1 or hi[i] > w.lim[i][1] + 1 for i in (0, 1)):
            raise JobError(tr("Projekt wychodzi poza pole robocze maszyny."))
    w.add("G21G90G17G94G54", "M5S0")
    w.s = 0
    if not w.known:                                     # plik: bieżące miejsce głowicy staje się punktem startu
        w.add("G92X0Y0")
    for o in plan.ops:
        w.setup(o)
        for k in range(max(1, o.passes)):
            if zz:
                w.move_z(z_depth(o, k))
            w.vector(o) if o.kind == "vector" else w.scan(o)
    w.finish(np.round(w.at * 1000) if w.rel else None)
    if not w.known:
        w.add("G92.1")
    w.add("M2")
    return w.out


def frame_job(bbox, dev: Device, opt: JobOptions, hull=None) -> list[bytes]:
    """Objazd ramki z wyłączonym laserem."""
    x0, y0, x1, y1 = bbox
    q = hull if hull is not None else [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
    cut = Cut(speed=dev.frame_speed, air=False)
    return build_job(Plan([Op("vector", cut, 0, (0, 0, 0), "", [np.asarray(q, float)])]), dev,
                     replace(opt, moves_only=True))


def bytes_per_second(plan: Plan, dev: Device) -> float:
    """Największa ilość danych, jakiej wymaga grawerowanie z zadaną prędkością."""
    top = 0.0
    for o in plan.ops:
        if o.kind == "vector" or not o.rows:
            continue
        n = mm = 0.0
        for r in o.rows:
            on = np.asarray(r.on, float)
            n += 2 + np.count_nonzero(np.diff(np.round(on * dev.grbl_smax / 100)))
            mm += abs(float(r.e[-1] - r.e[0]))
        if mm > 0:
            top = max(top, n * 12.5 / (mm / o.cut.speed))
    return top
