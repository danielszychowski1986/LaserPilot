"""Plan -> strumień GCC LaserPro Spirit (PCL z rozszerzeniami ESC! i wektorami HP-GL/2).

Format odtworzono z publicznie opisanych zapisów oryginalnego sterownika Windows (źródła:
LICENCJE-BIBLIOTEK.txt). Połączenie jest jednokierunkowe: maszyna przyjmuje zadanie do pamięci,
a uruchamia je i zatrzymuje operator na jej panelu.

Jednostki: PCL 1/508 cala = 0,05 mm (Y w stronę operatora), HP-GL 0,025 mm (Y od operatora),
moc i prędkość w 0,1 %. Potwierdzone zapisem: wektory, tabela pisaków, start względny.
Niepotwierdzone na maszynie: wiersze rastra (ESC*b#W, standard PCL)."""
from __future__ import annotations

import math
import unicodedata

import numpy as np

from ..core.devices import Device
from ..core.job import JobError, JobOptions
from ..core.planner import Op, Plan, rows_to_polys
from ..i18n import tr

PENS = 16
UNIT = 0.05                              # mm na jednostkę PCL
HP = 2                                   # jednostek HP-GL na jednostkę PCL
PPI = (30, 1524)
DPI = {127: 0.2, 254: 0.1, 508: 0.05, 1016: 0.025}      # rozdzielczość rastra -> odstęp linii [mm]
MEMORY = 30_000_000                      # maszyna ma 32 MB na wszystkie zadania
UEL = b"\x1b%-12345X"


def _e(s: str) -> bytes:
    return b"\x1b" + s.encode("ascii")


def pen_of(op: Op, dev: Device, off=False) -> tuple[int, int, int, int]:
    """(prędkość 0,1 %, moc 0,1 %, PPI, znaczniki) dla operacji."""
    c = op.cut
    v = min(1000, max(1, round(dev.speed_pct(c.speed) * 10)))
    p = 0 if off else min(1000, max(0, round(c.max_power * op.power_scale * 10)))
    return v, p, min(PPI[1], max(PPI[0], int(c.ppi))), 2 if c.air and not off else 0


def job_name(s: str) -> str:
    s = s.replace("ł", "l").replace("Ł", "L")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return "".join(c for c in s if c.isprintable())[:30].strip() or "LaserPilot"


def _pens(ops: list[Op], dev: Device, off: bool) -> tuple[list[tuple], list[int]]:
    """Tabela pisaków i numer pisaka (od 1) każdej operacji.

    Numery rosną w kolejności wykonywania, więc sortowanie według pisaka w maszynie jej nie zmieni."""
    need = [pen_of(o, dev, off) for o in ops]
    for keep_order in (True, False):
        table, num = [], []
        for q in need:
            if keep_order and table and table[-1] == q:
                n = len(table)
            elif not keep_order and q in table:
                n = table.index(q) + 1
            else:
                table.append(q)
                n = len(table)
            num.append(n)
        if len(table) <= PENS:
            return table, num
    raise JobError(tr("Zadanie używa {n} różnych ustawień mocy i prędkości, a laser GCC ma tylko {m} "
                      "pisaków. Podziel projekt na kilka zadań.", n=len(table), m=PENS))


class _Job:
    def __init__(self, dev: Device, opt: JobOptions):
        self.dev, self.opt = dev, opt
        self.rel = opt.start_from == "current"
        a = opt.anchor if self.rel and opt.anchor else (0.0, 0.0)
        self.off = np.array(a, float) - (0.0 if self.rel else np.array([dev.gcc_x0, 0.0]))
        self.out: list[bytes] = []

    def hp(self, q) -> np.ndarray:
        """Dokument [mm] -> HP-GL z osią Y w stronę operatora (znak odwracany przy zapisie)."""
        return np.round((np.asarray(q, float) - self.off) / UNIT * HP).astype(np.int64)

    def head(self, pen, x0: int, y0: int, box) -> None:
        """Początek bloku: ustawienia rastra, ramka zadania i pozycja startowa (jednostki PCL)."""
        v, p = pen[:2]
        n = (lambda k: f"{k:+d}") if self.rel else str
        if not self.rel and min(x0, y0) < 0:
            raise JobError(tr("Projekt wychodzi poza pole robocze maszyny."))
        ax, ay, bx, by = box
        for s in ("%1A", f"!r{v}I", f"!r{v}K", f"!r{p}P", "*t508R", "&u508D",
                  f"*p{bx - ax + 1}A", f"*p{by - ay + 1}B", f"*p-{x0 - ax}C", f"*p-{y0 - ay}D",
                  f"*p{n(x0)}E", f"*p{n(y0)}F", f"*p{n(x0)}X", f"*p{n(y0)}Y", "!m0S", "!s0S"):
            self.out.append(_e(s))

    def vectors(self, items: list[tuple[int, tuple, Op]]) -> None:
        """Jeden blok HP-GL: kolejne operacje różnią się tylko wybranym pisakiem."""
        lines = []
        for n, pen, o in items:
            polys = o.polys if o.kind == "vector" else rows_to_polys(o)
            polys = [q for a in polys if (q := _dedupe(self.hp(a))) is not None]
            if polys:
                lines.append((n, pen, polys * max(1, o.passes)))
        if not lines:
            return
        every = np.vstack([q for _, _, ps in lines for q in ps])
        lo, hi = every.min(axis=0) // HP, -(-every.max(axis=0) // HP)
        x0, y0 = (int(k) // HP for k in lines[0][2][0][0])
        self.head(lines[0][1], x0, y0, (*lo.tolist(), *hi.tolist()))
        x, y, s = x0 * HP, y0 * HP, [";PR;"]
        for n, _, polys in lines:
            s.append(f"SP{n};")
            for q in polys:
                q = q.tolist()
                if q[0] != [x, y]:
                    s.append(f"PU{q[0][0] - x},{y - q[0][1]};")
                    x, y = q[0]
                for a, b in q[1:]:
                    s.append(f"{'PU' if self.opt.moves_only else 'PD'}{a - x},{y - b};")
                    x, y = a, b
        s.append("PU;ZS0;RS0;")
        self.out += [_e("*r1A"), _e("*rC"), _e("%1B"), "".join(s).encode("ascii"), _e("%1A")]
        if self.rel:                             # powrót głowicy tam, gdzie zaczęła
            self.out += [_e(f"*p{-round(x / HP):+d}X"), _e(f"*p{-round(y / HP):+d}Y")]

    def raster(self, pen, o: Op, dpi: int) -> None:
        """Czarno-białe wiersze bez kompresji; bit 7 pierwszego bajtu to lewy punkt."""
        x0, y0, x1, y1 = o.bbox()
        px = DPI[dpi]
        k = round(px / UNIT * 2)                 # punkt rastra w jednostkach HP-GL
        gx, gy = (int(math.floor(v / HP)) for v in self.hp([[x0, y0]])[0])
        w = int(math.ceil((self.hp([[x1, y0]])[0][0] - gx * HP) / k))
        h = int(round((y1 - y0) / px)) + 1
        nb = (w + 7) // 8
        if nb * h > MEMORY:
            raise JobError(tr("Grawer jest za duży dla pamięci maszyny. Zwiększ odstęp linii albo "
                              "podziel projekt."))
        im = np.zeros((h, max(1, w)), np.uint8)
        for r in o.rows:
            e = self.hp(np.column_stack([r.e, np.full(len(r.e), r.c)]))[:, 0]
            e = np.clip(np.round((e - gx * HP) / k).astype(int), 0, w)
            j = min(h - 1, max(0, round((r.c - y0) / px)))
            for i in np.nonzero(np.asarray(r.on) > 0)[0]:
                a, b = sorted((e[i], e[i + 1]))
                im[j, a:b] = 1
        rows = np.packbits(im, axis=1)
        end = (gx + -(-w * k // HP), gy + -(-h * k // HP))
        body = [_e(f"*t{dpi}R"), _e("*r1A")]
        body += [_e(f"*b{nb}W") + r.tobytes() for r in rows]
        body += [_e("*rC"), _e("*t508R")]
        for _ in range(max(1, o.passes)):
            self.head(pen, gx, gy, (gx, gy, *end))
            self.out += body


def _dedupe(q: np.ndarray):
    keep = np.concatenate([[True], (np.diff(q, axis=0) != 0).any(axis=1)])
    q = q[keep]
    return q if len(q) > 1 else None


def raster_dpi(op: Op) -> int | None:
    """Rozdzielczość pasująca do odstępu linii albo None."""
    return next((d for d, p in DPI.items() if abs(op.cut.interval - p) < p * 0.03), None)


def build_job(plan: Plan, dev: Device, opt: JobOptions | None = None) -> list[bytes]:
    opt = opt or JobOptions()
    if not plan.ops:
        raise JobError(tr("Brak elementów do wycięcia (sprawdź warstwy i ich opcję Wyjście)."))
    if opt.start_from == "origin":
        raise JobError(tr("Laser GCC nie podaje programowi punktu użytkownika. Wybierz „Zacznij od: "
                          "bieżąca pozycja” i ustaw głowicę z panelu maszyny."))
    if dev.rotary:
        raise JobError(tr("Obrotnica w laserach GCC nie jest jeszcze obsługiwana. Wyłącz ją w "
                          "ustawieniach urządzenia."))
    for o in plan.ops:
        if o.cut.speed <= 0:
            raise JobError(tr("Warstwa {a}: prędkość musi być większa od zera.", a=o.name))
        if o.gray and o.cut.mode == "fill":
            raise JobError(tr("Warstwa {a}: laser GCC nie zmienia mocy w trakcie linii, więc stożek do pieczątek nie "
                              "zadziała. Wpisz w nim 0.", a=o.name))
        if o.gray:
            raise JobError(tr("Warstwa {a}: laser GCC nie zmienia mocy w trakcie linii, więc „Skala "
                              "szarości” nie zadziała. Wybierz np. metodę Jarvis.", a=o.name))
    b = plan.bbox()
    if opt.check_bounds:
        if opt.start_from == "absolute":
            out = b[0] < -0.01 or b[1] < -0.01 or b[2] > dev.width + 0.01 or b[3] > dev.height + 0.01
        else:
            out = b[2] - b[0] > dev.width + 0.01 or b[3] - b[1] > dev.height + 0.01
        if out:
            raise JobError(tr("Projekt wychodzi poza pole robocze maszyny."))

    # raster tylko na życzenie i tylko tam, gdzie format jest jednoznaczny
    as_raster = {}
    if dev.gcc_raster and not opt.moves_only:
        for i, o in enumerate(plan.ops):
            if o.kind != "hscan":
                continue
            as_raster[i] = raster_dpi(o)
            if as_raster[i] is None:
                raise JobError(tr("Warstwa {a}: grawerowanie rastrem wymaga odstępu linii 0,2, 0,1, 0,05 "
                                  "albo 0,025 mm.", a=o.name))
        if as_raster and opt.start_from != "absolute":
            raise JobError(tr("Grawerowanie rastrem działa na razie tylko z „Współrzędne bezwzględne”."))
        if len({pen_of(plan.ops[i], dev)[:2] for i in as_raster}) > 1:
            raise JobError(tr("Grawerowanie rastrem: wszystkie wypełnienia i obrazy w jednym zadaniu muszą "
                              "mieć tę samą moc i prędkość. Wykonaj warstwy osobno."))
    table, num = _pens(plan.ops, dev, opt.moves_only)

    j = _Job(dev, opt)
    full = table + [(500, 0, 400, 0)] * (PENS - len(table))      # nieużywane pisaki mają moc 0
    name = job_name(opt.name)
    j.out += [UEL, _e("E"), _e("!r0A"), _e(f"!m{len(name)}N{name}"), _e("!v16R" + "1" * PENS)]
    for k, i in (("I", 2), ("V", 0), ("P", 1)):
        j.out.append(_e(f"!v64{k}" + "".join(f"{q[i]:04d}" for q in full)))
    j.out += [_e("!v16D") + bytes(q[3] for q in full), _e("*t508R"), _e("&u508D"), _e("!r0N")]
    start, run = len(j.out), []
    for i, o in enumerate(plan.ops):
        pen = table[num[i] - 1]
        if i in as_raster:
            j.vectors(run)
            run = []
            j.raster(pen, o, as_raster[i])
        else:
            run.append((num[i], pen, o))
    j.vectors(run)
    if len(j.out) == start:
        raise JobError(tr("Brak elementów do wycięcia (sprawdź warstwy i ich opcję Wyjście)."))
    j.out += [_e("%1A"), _e("*r1A"), _e("*rC"), _e("E"), UEL] if as_raster and not run else \
        [_e("*r1A"), _e("*rC"), _e("E"), UEL]
    if sum(map(len, j.out)) > MEMORY:
        raise JobError(tr("Zadanie jest za duże dla pamięci maszyny. Podziel projekt na części."))
    return j.out


def frame_job(bbox, dev: Device, opt: JobOptions, hull=None) -> list[bytes]:
    """Obrys: same przejazdy z podniesionym pisakiem, dodatkowo z mocą 0."""
    from ..core.model import Cut
    x0, y0, x1, y1 = bbox
    q = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]], float) if hull is None else hull
    op = Op("vector", Cut(speed=dev.frame_speed, max_power=0, min_power=0, air=False), 0, (0, 0, 0),
            tr("Ramka"), [q])
    return build_job(Plan([op]), dev, JobOptions(opt.start_from, opt.anchor, True, opt.check_bounds,
                                                 "RAMKA"))
