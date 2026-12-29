"""Plan -> zadanie dla płytek Lihuiyu (LHYMICRO-GL).

Zadanie to lista odcinków. Po każdym program czeka, aż płytka skończy pracę, i dopiero wtedy zaczyna następny.
Płytka zna tylko ruchy względne, dlatego zadanie pamięta punkt startu, a dojazd do niego dodaje połączenie.
"""
from __future__ import annotations

import math

import numpy as np

from .. import __version__
from ..core.devices import Device
from ..core.job import JobError, JobOptions
from ..core.planner import Op, Plan, rows_to_polys
from ..i18n import tr
from .codes import MAX_STEP, MIL, RASTER_MAX, VECTOR_MAX, distance, min_speed, speed_code, speed_ok

JUMP = 256                               # dłuższe przejazdy między konturami idą szybkim ruchem [mil]
DRIFT = 15                               # tyle brakujących mili płytka nadrabia skosem na końcu linii
SAFE_VECTOR = 140.0                      # szybciej wózek może gubić kroki na zakrętach [mm/s]


class Job(list):
    """Odcinki zadania i punkt, w którym zaczyna się pierwszy z nich [mil od zera maszyny].

    home: tylko przy starcie od bieżącej pozycji - punkt, w którym ma wtedy stać głowica."""
    start: tuple[int, int] | None = None
    home: tuple[int, int] | None = None


def grid(dev: Device) -> np.ndarray:
    """Ile kroków silnika przypada na milimetr stołu, dla osi X i Y."""
    return np.array([dev.m2_scale_x, dev.m2_scale_y], float) / MIL


def _runs(on: np.ndarray, size: np.ndarray):
    """Skleja sąsiednie odcinki o tym samym stanie lasera: [(długość, świeci)]."""
    keep = size > 0
    on, size = on[keep], size[keep]
    if not len(on):
        return []
    cut = np.nonzero(np.diff(on))[0] + 1
    a = np.concatenate([[0], cut])
    return list(zip(np.add.reduceat(size, a).tolist(), on[a].tolist()))


def pulse_length(speed: float) -> int:
    """Najkrótszy impuls [mil]. Szybciej niż ok. 0,25 ms rura i tak nie zareaguje, a danych byłoby za dużo."""
    return min(4, max(1, round(speed / 40)))


def pulses(size, duty, phase=0.0, short=1):
    """Zamienia moc na gęstość impulsów. size: długości odcinków [mil], duty: 0-1. Zwraca [(długość, świeci)]."""
    size, duty = np.asarray(size, np.int64), np.clip(np.asarray(duty, float), 0.0, 1.0)
    if np.all((duty == 0) | (duty == 1)):
        return _runs(duty > 0, size)
    n = int(size.sum())
    each = np.repeat(duty, size)
    edge = np.arange(0, n, short)
    cell = np.diff(np.append(edge, n))
    level = np.add.reduceat(each, edge) / cell
    total = np.floor(np.cumsum(level) + phase % 1.0)
    return _runs(np.diff(np.concatenate([[0.0], total])) > 0, cell)


def _octants(pts: np.ndarray):
    """Łamana -> odcinki wzdłuż osi i pod kątem 45°, bo tylko takie płytka potrafi. [(sx, sy, długość)]."""
    out: list[list[int]] = []
    for dx, dy in np.diff(pts, axis=0).tolist():
        ax, ay = abs(dx), abs(dy)
        big, small = max(ax, ay), min(ax, ay)
        if not big:
            continue
        sx, sy = (dx > 0) - (dx < 0), (dy > 0) - (dy < 0)
        flat = (sx, 0) if ax >= ay else (0, sy)
        if small in (0, big):
            parts = [((sx, sy) if small else flat, big)]
        else:
            q = (2 * np.arange(big + 1, dtype=np.int64) * small + big) // (2 * big)
            d = np.diff(q)
            a = np.concatenate([[0], np.nonzero(np.diff(d))[0] + 1])
            n = np.diff(np.append(a, big))
            parts = [((sx, sy) if k else flat, m) for k, m in zip(d[a].tolist(), n.tolist())]
        for s, m in parts:
            if out and out[-1][0] == s[0] and out[-1][1] == s[1]:
                out[-1][2] += m
            else:
                out.append([*s, m])
    return out


class _Writer:
    def __init__(self, dev: Device, opt: JobOptions):
        self.dev, self.opt, self.out = dev, opt, Job()
        k = dev.rotary_scale()
        self.rot = np.array([k if dev.rotary_axis == "x" else 1.0,
                             k if dev.rotary_axis == "y" else 1.0]) if dev.rotary else np.ones(2)
        self.rel = opt.start_from != "absolute" and opt.anchor is not None
        self.known = not self.rel or opt.at is not None
        self.off = np.array(dev.to_machine(*opt.anchor), float) if self.rel else np.zeros(2)
        self.at = np.array(opt.at if self.rel and self.known else (0.0, 0.0), float)
        self.grid = grid(dev)
        self.x = self.y = 0
        self.b = bytearray()
        self.open = False                                # jesteśmy w środku programu (po S1E)
        self.left = self.top = self.on = self.xe = self.ye = False
        self.phase = 0.0

    def pts(self, a) -> np.ndarray:
        q = np.asarray(a, float).copy()
        if self.dev.origin_right:
            q[:, 0] = self.dev.width - q[:, 0]
        if self.dev.origin_front:
            q[:, 1] = self.dev.height - q[:, 1]
        return np.round(((q - self.off) * self.rot + self.at) * self.grid).astype(np.int64)

    # ------------------------------------------------------------ program
    def travel(self, x: int, y: int) -> None:
        """Przejazd zapisany przed literą N: obie osie jadą naraz szybkim ruchem."""
        dx, dy = x - self.x, y - self.y
        if dx:
            self.left = dx < 0
            self.b += (b"T" if self.left else b"B") + distance(abs(dx))
        if dy:
            self.top = dy < 0
            self.b += (b"L" if self.top else b"R") + distance(abs(dy))
        self.x, self.y = x, y

    def begin(self, code: bytes, x: int, y: int, horizontal=False, left=None, top=None) -> None:
        self.end()
        if self.out.start is None:
            self.out.start = self.x, self.y = x, y
        self.b += b"I" + code
        self.travel(x, y)
        self.left = self.left if left is None else left
        self.top = self.top if top is None else top
        self.b += b"N"
        self.declare(horizontal)
        self.b += b"S1E"
        self.open, self.on = True, False

    def declare(self, horizontal: bool) -> None:
        """Kierunki obu osi. Ostatni wskazuje oś, wzdłuż której głowica pracuje."""
        x, y = b"T" if self.left else b"B", b"L" if self.top else b"R"
        self.b += y + x if horizontal else x + y
        self.xe, self.ye = horizontal, not horizontal

    def end(self) -> None:
        if self.open:
            self.laser(False)
            self.b += b"FNSE"
            self.out.append(bytes(self.b))
            self.b.clear()
            self.open = False

    def laser(self, on: bool) -> None:
        if on != self.on:
            self.b += b"D" if on else b"U"
            self.on = on

    def aim(self, sx: int, sy: int) -> None:
        """Ustawia kierunek ruchu; w grawerowaniu nie wolno tym zmienić zwrotu osi."""
        if sx and sy:
            if (sx < 0) != self.left:
                self.left = sx < 0
                self.b += b"T" if self.left else b"B"
                self.ye = False
            if (sy < 0) != self.top:
                self.top = sy < 0
                self.b += b"L" if self.top else b"R"
                self.xe = False
            if not (self.xe and self.ye):
                self.b += b"M"
                self.xe = self.ye = True
        elif sx:
            if not self.xe or self.ye or (sx < 0) != self.left:
                self.left = sx < 0
                self.b += b"T" if self.left else b"B"
                self.xe, self.ye = True, False
        elif not self.ye or self.xe or (sy < 0) != self.top:
            self.top = sy < 0
            self.b += b"L" if self.top else b"R"
            self.xe, self.ye = False, True

    def step(self, sx: int, sy: int, n: int) -> None:
        self.b += distance(n)
        self.x += sx * n
        self.y += sy * n

    # ------------------------------------------------------------ cięcie
    def jump(self, x: int, y: int) -> None:
        """Przejazd między konturami bez wychodzenia z programu."""
        self.laser(False)
        if max(abs(x - self.x), abs(y - self.y)) <= JUMP:
            for sx, sy, n in _octants(np.array([[self.x, self.y], [x, y]])):
                self.aim(sx, sy)
                self.step(sx, sy, n)
            return
        only_y = self.ye and not self.xe
        if not (only_y and self.top) and y >= self.y:
            self.b += b"L"
        if not (only_y and not self.top) and y <= self.y:
            self.b += b"R"
        self.b += b"N"
        self.travel(x, y)
        self.b += b"SE"
        self.declare(False)

    def vector(self, op: Op, code: bytes, duty: float) -> None:
        for q in op.polys:
            m = self.pts(q)
            x, y = m[0].tolist()
            path = _octants(m)
            if not path:
                continue
            if not self.open:
                self.begin(code, x, y)
            elif (x, y) != (self.x, self.y):
                if self.dev.m2_jump:
                    self.jump(x, y)
                else:
                    self.begin(code, x, y)
            if 0 < duty < 1:                             # impulsy liczone wzdłuż całego konturu
                todo, at = pulses([sum(p[2] for p in path)], [duty], self.phase, pulse_length(op.cut.speed)), 0
                self.phase += 0.618
                ends = np.cumsum([n for n, _ in todo])
                for sx, sy, n in path:
                    self.aim(sx, sy)
                    while n:
                        k = int(np.searchsorted(ends, at, "right"))
                        part = min(n, int(ends[k]) - at)
                        self.laser(todo[k][1])
                        self.step(sx, sy, part)
                        n, at = n - part, at + part
            else:
                for sx, sy, n in path:
                    self.aim(sx, sy)
                    self.laser(duty > 0)
                    self.step(sx, sy, n)

    # ------------------------------------------------------------ grawerowanie
    def rows(self, op: Op, level) -> list:
        """Linie w milach: (stała, początek, kierunek, [(długość, świeci)])."""
        ax = 0 if op.kind == "hscan" else 1
        shift = self.dev.scan_offset(op.cut.speed) / 2 if op.cut.bidir else 0.0
        out, short, fwd = [], pulse_length(op.cut.speed), None
        for r in op.rows:
            e, v = r.e, level(np.asarray(r.on, float))
            lit = np.nonzero(v > 0)[0]
            if not len(lit):
                continue
            if op.cut.bidir and (e[-1] > e[0]) == fwd:   # po pominiętej linii kierunki mają się dalej zmieniać
                e, v = e[::-1], v[::-1]
                lit = np.nonzero(v > 0)[0]
            if shift:
                e = e + (shift if e[-1] > e[0] else -shift)
            a = np.empty((len(e), 2))
            a[:, ax], a[:, 1 - ax] = e, r.c
            m = self.pts(a)
            k = m[lit[0]:lit[-1] + 2, ax]
            d = 1 if k[-1] >= k[0] else -1
            todo = pulses(np.abs(np.diff(k)), v[lit[0]:lit[-1] + 1], self.phase, short)
            self.phase += 0.618
            while todo and not todo[-1][1]:
                todo.pop()
            c = int(m[0, 1 - ax])
            if todo and (not out or c != out[-1][0]):    # odstęp poniżej jednego kroku: linia się powtarza
                out.append((c, int(k[0]), d, todo))
                fwd = bool(e[-1] > e[0])
        return out

    def raster(self, op: Op, level) -> None:
        rows = self.rows(op, level)
        if not rows:
            return
        horizontal = op.kind == "hscan"
        gaps = [abs(b[0] - a[0]) for a, b in zip(rows, rows[1:])]
        same = any(a[2] == b[2] for a, b in zip(rows, rows[1:]))
        small = min(gaps, default=1)
        if same and small < 2:                           # za gęsto na powrót bez lasera: co druga linia wstecz
            rows = [(c, s, d, t) if i % 2 == 0 else (c, s + d * sum(n for n, _ in t), -d, t[::-1])
                    for i, (c, s, d, t) in enumerate(rows)]
            same = False
        step = min(MAX_STEP, max(1, small // 2 if same else small))
        code = speed_code(self.dev.board, op.cut.speed, step, horizontal)

        def go(n: int) -> None:                          # dalej w tę samą stronę
            if n > 0:
                self.step(*((d, 0) if horizontal else (0, d)), n)

        d = 0
        for c, s, way, todo in rows:
            here, line = (self.x, self.y) if horizontal else (self.y, self.x)
            turns = 0 if not self.open else 1 if way != d else 2
            sign = (-1 if (self.top if horizontal else self.left) else 1)
            left = (c - line) * sign - turns * step
            if not turns or not 0 <= left <= DRIFT or left and (c - line) * sign <= 0:
                nxt = next((q for q in rows if q[0] != c), None)
                back = nxt is not None and nxt[0] < c if not turns else c < line
                flags = {"left": way < 0, "top": back} if horizontal else {"left": back, "top": way < 0}
                self.begin(code, *((s, c) if horizontal else (c, s)), horizontal, **flags)
                d, here = way, s
            else:
                self.laser(False)
                if turns == 1:
                    go((s - here) * d)                   # następna linia zaczyna się dalej niż ta się skończyła
                if left:
                    sx, sy = (d, sign) if horizontal else (sign, d)
                    self.b += b"M"
                    self.xe = self.ye = True
                    self.step(sx, sy, left)
                self.turn(horizontal, step, sign)
                d = -d
                if turns == 2:
                    here = self.x if horizontal else self.y
                    go((s - here) * d)
                    self.turn(horizontal, step, sign)
                    d = -d
                here = self.x if horizontal else self.y
                go((s - here) * d)
            for n, on in todo:
                self.laser(on)
                go(n)
        self.end()

    def turn(self, horizontal: bool, step: int, sign: int) -> None:
        """Zmiana zwrotu: płytka sama hamuje, zawraca, przechodzi do następnej linii i gasi laser."""
        if horizontal:
            self.left = not self.left
            self.b += b"T" if self.left else b"B"
            self.y += sign * step
        else:
            self.top = not self.top
            self.b += b"L" if self.top else b"R"
            self.x += sign * step
        self.xe, self.ye, self.on = horizontal, not horizontal, False


def check_speed(op: Op, dev: Device) -> None:
    raster = op.kind != "vector"
    v, top = op.cut.speed, RASTER_MAX if raster else VECTOR_MAX
    if not (v > 0 and math.isfinite(v)):
        raise JobError(tr("Warstwa {a}: prędkość musi być większa od zera.", a=op.name))
    if v > top:
        raise JobError(tr("Warstwa {a}: ta płytka {b} najwyżej {c:g} mm/s.", a=op.name,
                          b=tr("grawerować może") if raster else tr("ciąć może"), c=top))
    if not speed_ok(dev.board, v, raster):
        if dev.board == "B2" and not raster and v >= 7:
            raise JobError(tr("Warstwa {a}: płytka B2 nie zna prędkości od 7 do 9,5 mm/s. Wybierz mniejszą albo "
                              "większą.", a=op.name))
        raise JobError(tr("Warstwa {a}: najmniejsza prędkość tej płytki to {b:g} mm/s.", a=op.name,
                          b=min_speed(dev.board, raster)))


def as_lines(op: Op, dev: Device) -> Op:
    """Zbyt rzadkie linie płytka musi rysować jak kontury."""
    if op.kind == "vector" or len(op.rows) < 2:
        return op
    c = np.array([r.c for r in op.rows])
    gap = np.abs(np.diff(c))
    gap = gap[gap > 1e-6]
    k = grid(dev)[1 if op.kind == "hscan" else 0]
    if not len(gap) or gap.min() * k <= MAX_STEP + DRIFT:
        return op
    return Op("vector", op.cut, op.layer, op.color, op.name, rows_to_polys(op), [], False, op.power_scale, op.passes,
              op.first_pass)


def build_job(plan: Plan, dev: Device, opt: JobOptions | None = None) -> Job:
    opt = opt or JobOptions()
    if not plan.ops:
        raise JobError(tr("Brak elementów do wycięcia (sprawdź warstwy i ich opcję Wyjście)."))
    w = _Writer(dev, opt)
    b = plan.bbox()
    m = w.pts([[b[0], b[1]], [b[2], b[3]]])
    if opt.check_bounds and w.known:                     # po drugiej stronie stołu nie ma krańcówek
        lo, hi = m.min(axis=0), m.max(axis=0)
        top = np.round(np.array([dev.width, dev.height]) * w.grid)
        ok = [dev.rotary and dev.rotary_axis == a for a in "xy"]
        if any(not ok[i] and (lo[i] < -1 or hi[i] > top[i] + 1) for i in (0, 1)):
            raise JobError(tr("Projekt wychodzi poza pole robocze maszyny."))
    for o in plan.ops:
        o = as_lines(o, dev)
        check_speed(o, dev)
        c, full = o.cut, o.cut.laser1 and o.cut.max_power > 0 and not opt.moves_only
        scale = max(0.0, min(1.0, c.max_power / 100 * o.power_scale))
        if dev.m2_power == "pwm":
            w.end()
            p = round(1000 * scale) if full else 0
            w.out.append(b"AT1" + bytes([p // 254, p % 254]))
        duty = 0.0 if not full else scale if dev.m2_power == "pulse" else 1.0
        code = b"" if o.kind != "vector" else speed_code(dev.board, c.speed)

        def level(on, o=o, duty=duty, top=max(0.01, c.max_power)):
            return np.clip(on / top, 0, 1) * duty if o.gray else (on > 0) * duty
        for _ in range(max(1, o.passes)):
            w.vector(o, code, duty) if o.kind == "vector" else w.raster(o, level)
        w.end()
    if w.out.start is None:
        raise JobError(tr("Brak elementów do wycięcia (sprawdź warstwy i ich opcję Wyjście)."))
    if w.rel and opt.start_from == "current":            # głowica wróci tu po zadaniu
        w.out.home = tuple(np.round(w.at * w.grid).astype(int).tolist())
    return w.out


def frame_job(bbox, dev: Device, opt: JobOptions, hull=None) -> Job:
    """Objazd ramki z wyłączonym laserem."""
    from dataclasses import replace

    from ..core.model import Cut
    x0, y0, x1, y1 = bbox
    q = hull if hull is not None else [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
    cut = Cut(speed=min(dev.frame_speed, SAFE_VECTOR), air=False)
    return build_job(Plan([Op("vector", cut, 0, (0, 0, 0), "", [np.asarray(q, float)])]), dev,
                     replace(opt, moves_only=True))


def to_file(job: Job) -> bytes:
    """Plik EGV, jaki czytają LaserDRW, K40 Whisperer i MeerK40t. Program jest jeden i zaczyna się w miejscu,
    w którym ma stać głowica: po bazowaniu w zerze maszyny, a przy starcie od bieżącej pozycji tam, gdzie jest."""
    body = b""
    for s in job:
        if s.startswith(b"AT"):
            continue
        if not body:
            dx, dy = (a - b for a, b in zip(job.start, job.home or (0, 0)))
            way = (b"T" if dx < 0 else b"B") + distance(abs(dx)) if dx else b""
            way += (b"L" if dy < 0 else b"R") + distance(abs(dy)) if dy else b""
            s = s.replace(b"N", way + b"N", 1)
        body = body[:-4] + b"@NSE" + s[1:] if body else s
    head = f"Document type : LHYMICRO-GL file\nFile version: 1.0.01\nCopyright: Unknown\n" \
           f"Creator-Software: LaserPilot {__version__}\n\n%0%0%0%0%"
    return head.encode("ascii") + body


def packets(segment: bytes) -> list[bytes]:
    """Paczki po 30 znaków. Końcówka jest dopełniana literą F (rozkazy AT zerami)."""
    fill = b"\0" if segment.startswith(b"AT") else b"F"
    return [segment[i:i + 30].ljust(30, fill) for i in range(0, len(segment), 30)]
