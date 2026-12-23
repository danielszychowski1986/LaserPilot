"""Plan -> polecenia Ruida (.rd) oraz odczyt plików .rd."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..i18n import tr
from . import protocol as p
from ..core.devices import Device
from ..core.job import JobError, JobOptions, z_depth, z_moves
from ..core.planner import Op, Plan


def _um(dev: Device, pts: np.ndarray, off, rot) -> np.ndarray:
    q = np.asarray(pts, float).copy()
    if dev.origin_right:
        q[:, 0] = dev.width - q[:, 0]
    if dev.origin_front:
        q[:, 1] = dev.height - q[:, 1]
    q -= off
    q *= rot
    return np.round(q * 1000).astype(np.int64)


# polecenia mocy laserów 1-4: w nagłówku warstwy (min, maks), w zadaniu (min, maks) i zmiana mocy w trakcie linii
_HEAD = ((0x31, 0x32), (0x41, 0x42), (0x35, 0x36), (0x37, 0x38))
_LIVE = ((0x01, 0x02), (0x21, 0x22), (0x05, 0x06), (0x07, 0x08))
_NOW = (0xC7, 0xC0, 0xC2, 0xC3)


class _Writer:
    def __init__(self, dev: Device, opt: JobOptions):
        self.dev, self.opt = dev, opt
        self.cmds: list[bytes] = []
        self.z = 0                                   # o ile przesunęliśmy oś Z od początku zadania [µm]
        self.x = self.y = None
        self.since_abs = 0
        k = dev.rotary_scale()
        self.rot = np.array([k if dev.rotary_axis == "x" else 1.0,
                             k if dev.rotary_axis == "y" else 1.0]) if dev.rotary else np.ones(2)
        if opt.start_from == "absolute" or opt.anchor is None:
            self.off = np.zeros(2)
        else:
            self.off = np.array(dev.to_machine(*opt.anchor), float)

    def add(self, *cs: bytes) -> None:
        self.cmds.extend(cs)

    def go(self, x: int, y: int, cut: bool) -> None:
        if self.x is not None:
            dx, dy = x - self.x, y - self.y
            if dx == 0 and dy == 0:
                return
            if abs(dx) <= p.MAX_REL and abs(dy) <= p.MAX_REL and self.since_abs < 200:
                self.since_abs += 1
                self.x, self.y = x, y
                self.cmds.append(p.cut_rel(dx, dy) if cut else p.move_rel(dx, dy))
                return
        self.since_abs = 0
        self.x, self.y = x, y
        self.cmds.append(p.cut_abs(x, y) if cut else p.move_abs(x, y))

    def pts(self, a: np.ndarray) -> np.ndarray:
        return _um(self.dev, a, self.off, self.rot)

    def move_z(self, depth: float, layer: int, last=False) -> None:
        """Przesuwa oś Z z wyłączonym laserem. Taką samą sekwencję zapisuje LightBurn (ruch jest względny)."""
        z = round(self.dev.z_machine(depth) * 1000)
        if z == self.z:
            return
        v = b"\xC9\x03" + p.enc_speed(max(0.1, self.dev.z_speed))
        self.add(b"\xCA\x01\x05", v, b"\xCA\x01\x00", b"\xCA\x02" + bytes((layer,)), b"\xCA\x01\x30",
                 b"\xCA\x01\x10", b"\xCA\x03\x03", b"\x80\x03" + p.enc35(z - self.z), *([] if last else [v]))
        self.z = z

    # ------------------------------------------------------------ operacje
    def vector(self, op: Op) -> None:
        for q in op.polys:
            m = self.pts(q).tolist()
            self.go(*m[0], False)
            for x, y in m[1:]:
                self.go(x, y, not self.opt.moves_only)

    def scan(self, op: Op) -> None:
        horiz = op.kind == "hscan"
        ax = 0 if horiz else 1
        shift = self.dev.scan_offset(op.cut.speed) / 2 if op.cut.bidir else 0.0
        mv, ct = (0x8A, 0xAA) if horiz else (0x8B, 0xAB)
        for r in op.rows:
            e = r.e
            if shift:                                # kompensacja opóźnienia przy skanie w obie strony
                e = e + (shift if e[-1] > e[0] else -shift)
            a = np.empty((len(e), 2))
            a[:, ax], a[:, 1 - ax] = e, r.c
            m = self.pts(a)
            self.go(int(m[0, 0]), int(m[0, 1]), False)
            d = np.diff(m[:, ax])
            on = np.asarray(r.on) > 0
            if op.gray:
                last = -1.0
                for i in range(len(d)):
                    if on[i] and r.on[i] != last:
                        last = r.on[i]
                        for n in lasers_on(op, self.dev):
                            self.add(bytes((_NOW[n - 1],)) + p.enc_power(_gray(op.cut, last, n)))
                    self.go(int(m[i + 1, 0]), int(m[i + 1, 1]), bool(on[i]))
                continue
            nz = d != 0
            d, on = d[nz], on[nz]
            if np.abs(d).max(initial=0) > p.MAX_REL:     # długie odcinki dzielimy na kilka ruchów
                k = np.abs(d) // p.MAX_REL + 1
                q, rest = np.divmod(d, k)
                i = np.arange(k.sum()) - np.repeat(np.cumsum(k) - k, k)
                d, on = np.repeat(q, k) + (i < np.repeat(rest, k)), np.repeat(on, k)
            b = np.empty((len(d), 3), np.uint8)
            b[:, 0] = np.where(on, ct, mv)
            b[:, 1] = (d >> 7) & 0x7F
            b[:, 2] = d & 0x7F
            blob = b.tobytes()
            self.cmds.extend(blob[i:i + 1020] for i in range(0, len(blob), 1020))
            self.x, self.y = int(m[-1, 0]), int(m[-1, 1])


def _bbox_um(w: _Writer, op_or_plan):
    b = op_or_plan.bbox()
    m = w.pts(np.array([[b[0], b[1]], [b[2], b[3]]]))
    return [int(v) for v in (*m.min(axis=0), *m.max(axis=0))]


def lasers_on(op: Op, dev: Device) -> list[int]:
    return [n for n in range(1, min(4, max(1, dev.lasers)) + 1) if op.cut.laser(n)[0]]


def _powers(op: Op, dev: Device, off: bool) -> list[tuple[float, float]]:
    """Moc (min, maks) kolejnych laserów. Dla dwóch pierwszych zawsze, bo tak wyglądają zwykłe pliki RD."""
    on = [] if off else lasers_on(op, dev)
    out = []
    for n in range(1, max(2, min(4, dev.lasers)) + 1):
        _, lo, hi = op.cut.laser(n)
        out.append((lo * op.power_scale, hi * op.power_scale) if n in on else (0.0, 0.0))
    return out


def _gray(c, v: float, n: int) -> float:
    """Odcień policzony z zakresu mocy lasera 1 przełożony na zakres lasera n."""
    if n == 1:
        return v
    _, a, b = c.laser(1)
    _, lo, hi = c.laser(n)
    return max(0.1, min(100.0, lo + (hi - lo) * (v - a) / (b - a) if b - a > 0.01 else hi * v / max(0.1, b)))


def build_job(plan: Plan, dev: Device, opt: JobOptions | None = None) -> list[bytes]:
    """Kompletne zadanie jako lista poleceń (nieszyfrowanych)."""
    opt = opt or JobOptions()
    if not plan.ops:
        raise JobError(tr("Brak elementów do wycięcia (sprawdź warstwy i ich opcję Wyjście)."))
    if len(plan.ops) > 120:
        raise JobError(tr("Za dużo operacji ({a}). Połącz warstwy lub wypełniaj wszystkie kształty "
                          "razem.", a=len(plan.ops)))
    for o in plan.ops:
        if o.cut.speed <= 0:
            raise JobError(tr("Warstwa {a}: prędkość musi być większa od zera.", a=o.name))
        if not lasers_on(o, dev):
            raise JobError(tr("Warstwa {a}: żaden laser tej maszyny nie jest włączony. Włącz go w ustawieniach "
                              "cięcia.", a=o.name))
    zz = z_moves(plan, dev, opt)
    w = _Writer(dev, opt)
    x0, y0, x1, y1 = _bbox_um(w, plan)
    if opt.check_bounds and opt.start_from == "absolute":
        W, H = dev.width * 1000, dev.height * 1000
        if dev.rotary:
            W = math.inf if dev.rotary_axis == "x" else W
            H = math.inf if dev.rotary_axis == "y" else H
        if x0 < -1 or y0 < -1 or x1 > W + 1 or y1 > H + 1:
            raise JobError(tr("Projekt wychodzi poza pole robocze maszyny."))
    e = p.enc35
    lo, hi = e(x0) + e(y0), e(x1) + e(y1)
    w.add({"absolute": p.REF_MACHINE, "origin": p.REF_ORIGIN, "current": p.REF_CURRENT}
          [opt.start_from])
    if opt.start_from == "absolute":
        w.add(b"\xE6\x01")
    w.add(b"\xF0", b"\xF1\x02\x00", p.START, b"\xE7\x06" + e(0) * 2, b"\xE7\x38\x00",
          b"\xE7\x03" + lo, b"\xE7\x07" + hi, b"\xE7\x50" + lo, b"\xE7\x51" + hi,
          b"\xE7\x04" + p.enc14(1) * 2 + e(0) * 2, b"\xE7\x05\x00")
    for i, o in enumerate(plan.ops):
        n = bytes((i,))
        pw = _powers(o, dev, opt.moves_only)
        bx = _bbox_um(w, o)
        l, h = n + e(bx[0]) + e(bx[1]), n + e(bx[2]) + e(bx[3])
        w.add(b"\xC9\x04" + n + p.enc_speed(o.cut.speed),
              *(b"\xC6" + bytes((k,)) + n + p.enc_power(v) for ks, vs in zip(_HEAD, pw) for k, v in zip(ks, vs)),
              b"\xCA\x06" + n + p.enc_color(o.color), b"\xCA\x41" + n + b"\x00",
              b"\xE7\x52" + l, b"\xE7\x53" + h, b"\xE7\x61" + l, b"\xE7\x62" + h)
    w.add(b"\xCA\x22" + bytes((len(plan.ops) - 1,)),
          b"\xE7\x54\x00" + e(0), b"\xE7\x54\x01" + e(0),
          b"\xE7\x55\x00" + e(0), b"\xE7\x55\x01" + e(0), b"\xF1\x03" + e(0) * 2,
          b"\xE7\x0A" + e(0), b"\xEA\x00", b"\xE7\x60\x00", b"\xE7\x0B\x00",
          b"\xE7\x13" + lo, b"\xE7\x17" + hi, b"\xE7\x23" + e(0) * 2, b"\xE7\x24\x00",
          b"\xE7\x08" + p.enc14(1) * 2 + e(0) * 2)
    for i, o in enumerate(plan.ops):
        mode = {"vector": 0, "hscan": 1 if o.cut.bidir else 2,
                "vscan": 3 if o.cut.bidir else 4}[o.kind]
        mask = sum(1 << n - 1 for n in lasers_on(o, dev))
        start = [b"\xCA\x02" + bytes((i,)), b"\xCA\x01" + bytes((mode,)), b"\xCA\x01\x30",
              b"\xCA\x01\x10", b"\xCA\x01\x13" if o.cut.air and not opt.moves_only
              else b"\xCA\x01\x12",
              b"\xC9\x02" + p.enc_speed(o.cut.speed),
              b"\xC6\x12" + p.enc_time(o.cut.on_delay), b"\xC6\x13" + p.enc_time(o.cut.off_delay),
              *(b"\xC6" + bytes((k,)) + p.enc_power(v) for ks, vs in zip(_LIVE, _powers(o, dev, opt.moves_only))
                for k, v in zip(ks, vs)),
              b"\xCA\x03" + bytes((mask,)), b"\xCA\x10\x00"]
        for k in range(max(1, o.passes)):
            fresh = not k
            if k and zz and round(z_depth(o, k) * 1000) != round(z_depth(o, k - 1) * 1000):
                w.add(b"\xE7\x00", b"\xCA\x01\x00")      # inna wysokość: przejście staje się osobnym blokiem
                w.move_z(z_depth(o, k), i)
                fresh = True
            elif zz and not k:
                w.move_z(z_depth(o, 0), i)
            if fresh:
                w.add(*start)
                w.x = w.y = None             # pierwszy ruch w warstwie zawsze bezwzględny
            w.vector(o) if o.kind == "vector" else w.scan(o)
        w.add(b"\xE7\x00", b"\xCA\x01\x00")
    if zz:
        w.move_z(0.0, len(plan.ops) - 1, True)     # na koniec wraca na wysokość z początku zadania
    w.add(b"\xEB")
    w.add(b"\xE5\x05" + e(int(np.frombuffer(b"".join(w.cmds), np.uint8).sum(dtype=np.int64)) + p.EOF[0]))
    w.add(p.EOF)
    return w.cmds


def frame_job(bbox, dev: Device, opt: JobOptions, hull=None, speed=200.0) -> list[bytes]:
    """Obrys bez włączania lasera."""
    from ..core.model import Cut
    x0, y0, x1, y1 = bbox
    q = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]], float) if hull is None else hull
    op = Op("vector", Cut(speed=speed, max_power=0, min_power=0, air=False), 0, (0, 0, 0), tr("Ramka"), [q])
    opt = JobOptions(opt.start_from, opt.anchor, True, opt.check_bounds)
    return build_job(Plan([op]), dev, opt)


def save_rd(path: str, cmds: list[bytes], magic: int = p.MAGIC_DEFAULT) -> None:
    with open(path, "wb") as f:
        f.write(p.Swizzler(magic).encode(b"".join(cmds)))


# ---------------------------------------------------------------- odczyt
@dataclass
class RdLayer:
    speed: float = 0.0
    pmin: float = 0.0
    pmax: float = 0.0
    pmin2: float = 0.0
    pmax2: float = 0.0
    pmin3: float = 0.0
    pmax3: float = 0.0
    pmin4: float = 0.0
    pmax4: float = 0.0
    mask: int = 0                                              # które lasery świecą: bit 0 = laser 1
    z: float = 0.0                                             # położenie osi Z względem początku zadania [mm]
    color: tuple[int, int, int] = (0, 0, 0)
    mode: int = 0
    air: bool = False
    polys: list[np.ndarray] = field(default_factory=list)      # µm, układ maszyny


@dataclass
class RdJob:
    layers: list[RdLayer]
    ref: str
    bbox: tuple[int, int, int, int] | None
    checksum_ok: bool | None
    magic: int
    commands: int


_FIELD = {c: ("pmin", "pmax")[i] + (str(n + 1) if n else "") for n, q in enumerate(_LIVE) for i, c in enumerate(q)}


def parse_rd(data: bytes, magic: int | None = None) -> RdJob:
    from .simulator import _MOTION, apply_motion
    magic = p.guess_magic(data) if magic is None else magic
    cmds = p.split_commands(p.Swizzler(magic).decode(data))
    if not cmds or cmds[0][0] < 0x80:
        raise ValueError(tr("To nie jest prawidłowy plik .rd"))
    layers: dict[int, RdLayer] = {}
    cur = RdLayer()
    ref, lo, hi = "absolute", None, None
    x = y = 0
    line: list = []
    total, ok = 0, None
    mask, z = 1, 0

    def flush():
        if len(line) > 1:
            cur.polys.append(np.array(line, float))
        line.clear()

    for c in cmds:
        k = c[:2]
        if c[0] in _MOTION and len(c) >= 3:
            nx, ny, cut = apply_motion(c, x, y)
            if cut:
                if not line:
                    line.append((x, y))
                    if not cur.polys:
                        cur.mask, cur.z = mask, z / 1000
                line.append((nx, ny))
            else:
                flush()
            x, y = nx, ny
        elif k in (p.REF_MACHINE, p.REF_ORIGIN, p.REF_CURRENT):
            ref = {0x10: "absolute", 0x11: "origin", 0x12: "current"}[c[1]]
        elif k == b"\xE7\x03":
            lo = (p.dec35(c[2:7]), p.dec35(c[7:12]))
        elif k == b"\xE7\x07":
            hi = (p.dec35(c[2:7]), p.dec35(c[7:12]))
        elif c[0] == 0xCA and len(c) > 2:
            if c[1] == 0x03:
                mask = c[2]
            elif c[1] == 0x02:
                flush()
                cur = layers.setdefault(c[2], RdLayer())
            elif c[1] == 0x06:
                v = p.dec35u(c[3:8])
                layers.setdefault(c[2], RdLayer()).color = (v & 255, v >> 8 & 255, v >> 16 & 255)
            elif c[1] == 0x01:
                flush()
                if 0 < c[2] < 5:             # 5 zapowiada ruch osi Z
                    cur.mode = c[2]
                elif c[2] in (0x12, 0x13):
                    cur.air = c[2] == 0x13
        elif k == b"\xC9\x02":
            flush()
            cur.speed = p.dec35(c[2:7]) / 1000
        elif c[0] == 0xC6 and c[1] in _FIELD:
            setattr(cur, _FIELD[c[1]], round(p.dec_power(c[2:4]), 2))
        elif k == b"\x80\x03" and len(c) == 7:
            flush()
            z += p.dec35(c[2:7])
        elif k == b"\xE5\x05":
            ok = p.dec35u(c[2:7]) == (total + p.EOF[0]) & 0xFFFFFFFF
        elif c == p.EOF:
            break
        total += sum(c)
    flush()
    ls = [la for _, la in sorted(layers.items()) if la.polys]
    if not ls and cur.polys:
        ls = [cur]
    return RdJob(ls, ref, (*lo, *hi) if lo and hi else None, ok, magic, len(cmds))
