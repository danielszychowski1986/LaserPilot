"""Ścisły odczyt strumienia GCC Spirit: symulator maszyny i kontrola generatora.

Nieznane polecenie jest błędem - dzięki temu testy wychwytują literówki w formacie."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

UEL = b"\x1b%-12345X"
_CMD = re.compile(rb"\x1b([%!*&])([a-z]?)([+-]?\d*)([A-Z])")
_HP = re.compile(r"(PR|PA|SP|PU|PD|ZS|RS)((?:-?\d+(?:,-?\d+)*)?);")


class DecodeError(ValueError):
    pass


@dataclass
class Line:
    pen: int
    pts: np.ndarray                      # mm, X w prawo, Y w stronę operatora


@dataclass
class Raster:
    x: float
    y: float
    pitch: float
    speed: int
    power: int
    rows: list[bytes] = field(default_factory=list)


@dataclass
class Job:
    name: str = ""
    speed: list[int] = field(default_factory=list)
    power: list[int] = field(default_factory=list)
    ppi: list[int] = field(default_factory=list)
    flags: bytes = b""
    relative: bool | None = None
    lines: list[Line] = field(default_factory=list)
    moves: list[np.ndarray] = field(default_factory=list)     # przejazdy z podniesionym pisakiem
    rasters: list[Raster] = field(default_factory=list)
    end: tuple[float, float] = (0.0, 0.0)
    box: list = field(default_factory=list)                   # zadeklarowane ramki bloków [mm]

    def bbox(self):
        a = [q.pts for q in self.lines] + self.moves
        for r in self.rasters:
            w = max(map(len, r.rows), default=0) * 8 * r.pitch
            a.append(np.array([[r.x, r.y], [r.x + w, r.y + len(r.rows) * r.pitch]]))
        a = np.vstack(a)
        return (*a.min(axis=0), *a.max(axis=0))


def decode(data: bytes, head=(0.0, 0.0)) -> Job:
    """head: pozycja głowicy [mm] przed zadaniem (dla startu względnego)."""
    if not data.startswith(UEL) or not data.endswith(UEL):
        raise DecodeError("brak ESC%-12345X na początku lub końcu")
    j, i, end = Job(), len(UEL), len(data) - len(UEL)
    unit, dpi, mode = 25.4 / 300, 300, "A"
    x, y = head
    rs = {"I": 0, "K": 0, "P": 0}
    p: dict[str, tuple[bool, float]] = {}
    raster: Raster | None = None
    resets = 0
    while i < end:
        if data[i:i + 2] == b"\x1bE":
            resets += 1
            i += 2
            continue
        m = _CMD.match(data, i)
        if not m:
            raise DecodeError(f"nieznane dane w miejscu {i}: {data[i:i + 20]!r}")
        i = m.end()
        kind, grp, num, op = (s.decode() for s in m.groups())
        n = int(num or 0)
        key = kind + grp + op
        if key == "%A" and n == 1:
            mode = "A"
        elif key == "%B" and n == 1:
            k = data.index(b"\x1b", i)
            x, y = _hpgl(j, data[i:k].decode("ascii"), x, y)
            i, mode = k, "B"
        elif mode == "B":
            raise DecodeError(f"polecenie PCL {key} w trybie HP-GL")
        elif key == "!mN":
            j.name = data[i:i + n].decode("ascii")
            i += n
        elif key in ("!vI", "!vV", "!vP", "!vZ"):
            t = data[i:i + n]
            if n != 64 or not t.isdigit():
                raise DecodeError(f"zła tabela pisaków {key}")
            v = [int(t[a:a + 4]) for a in range(0, 64, 4)]
            if op != "Z":
                setattr(j, {"I": "ppi", "V": "speed", "P": "power"}[op], v)
            if op in "VP" and max(v) > 1000:
                raise DecodeError(f"wartość powyżej 100 % w {key}")
            i += n
        elif key in ("!vD", "!vR"):
            if op == "D":
                j.flags = data[i:i + n]
            i += n
        elif key in ("!rI", "!rK", "!rP"):
            rs[op] = n
        elif key in ("!rA", "!rN", "!mS", "!sS", "!hT"):
            pass
        elif key == "*tR":
            dpi = n
        elif key == "&uD":
            unit = 25.4 / n
        elif kind == "*" and grp == "p" and op in "ABCDEFXY":
            rel = num[:1] in ("+", "-")
            p[op] = rel, n * unit
            if op in "XY":
                j.relative = rel if j.relative is None else j.relative
                if op == "X":
                    x = x + n * unit if rel else n * unit
                else:
                    y = y + n * unit if rel else n * unit
                if op == "Y" and all(k in p for k in "ABCDEF"):
                    if p["E"] != p["X"] or p["F"] != p["Y"]:
                        raise DecodeError("start bloku inny niż pozycja kursora")
                    a, b = x + p["C"][1], y + p["D"][1]
                    j.box.append((a, b, a + p["A"][1] - unit, b + p["B"][1] - unit))
                    p.clear()
        elif key == "*rA":
            raster = Raster(x, y, 25.4 / dpi, rs["I"], rs["P"])
            if rs["I"] != rs["K"]:
                raise DecodeError("różne prędkości rastra")
        elif key == "*bW":
            if raster is None:
                raise DecodeError("wiersz poza rastrem")
            raster.rows.append(data[i:i + n])
            i += n
        elif key == "*rC":
            if raster is None:
                raise DecodeError("koniec rastra bez początku")
            if raster.rows:
                j.rasters.append(raster)
                y += len(raster.rows) * raster.pitch
            raster = None
        else:
            raise DecodeError(f"nieznane polecenie ESC{kind}{grp}{num}{op}")
    if resets != 2:
        raise DecodeError("zadanie musi zaczynać się i kończyć poleceniem ESC E")
    j.end = x, y
    return j


def _hpgl(j: Job, s: str, x: float, y: float):
    s = s.lstrip(";").replace("\n", "")
    pos, pen, rel = 0, 0, False
    line: list = []

    def flush():
        if len(line) > 1:
            j.lines.append(Line(pen, np.array(line)))
        line.clear()

    while pos < len(s):
        m = _HP.match(s, pos)
        if not m:
            raise DecodeError(f"nieznane HP-GL: {s[pos:pos + 20]!r}")
        pos = m.end()
        c, v = m[1], [int(k) for k in m[2].split(",")] if m[2] else []
        if c in ("PR", "PA"):
            rel = c == "PR"
        elif c == "SP":
            flush()
            pen = v[0]
            if not 1 <= pen <= 16:
                raise DecodeError(f"zły numer pisaka {pen}")
        elif c in ("PU", "PD"):
            if not rel:
                raise DecodeError("ruch bez PR: maszyna może wtedy strzelać podczas przejazdów")
            if v and not pen:
                raise DecodeError("ruch bez wybranego pisaka")
            if c == "PU":
                flush()
            for a, b in zip(v[::2], v[1::2], strict=True):
                nx, ny = x + a * 0.025, y - b * 0.025
                if c == "PD":
                    if not line:
                        line.append((x, y))
                    line.append((nx, ny))
                else:
                    j.moves.append(np.array([[x, y], [nx, ny]]))
                x, y = nx, ny
    flush()
    return x, y
