"""Ustawienia z RDWorks i K40 Whisperer.

RDWorks: biblioteka parametrów Param.lib (tekst INI) i projekty .rld (warstwy, które są w projekcie użyte).
K40 Whisperer: k40_whisperer.txt albo dowolny plik zapisany w nim jako ustawienia. Pliki są tylko odczytywane.

Układ plików .rld nie jest nigdzie oficjalnie opisany. Położenie pól ustalili i opisali autorzy projektów
studioya/rld_generator (RDWorks 8.01.24) i bartwaw/XS_to_LBRN (nowsze wydania).
"""
from __future__ import annotations

import configparser
import math
import os
import re
import struct
from pathlib import Path

from ..core.devices import new_device
from ..core.model import Cut
from ..i18n import tr
from ..lihuiyu.codes import BOARDS
from .lightburn import Item

EXT = (".lib", ".rld")
RLD = b"\x0fRDFILEVER"
SET = re.compile(r"\(\s*k40_whisperer_set\s+(\w+)\s+(.*?)\s*\)\s*$", re.M)
COLORS = {"000000": tr("czarna"), "0000ff": tr("niebieska"), "ff0000": tr("czerwona"), "00ff00": tr("zielona"),
          "ffff00": tr("żółta"), "ff00ff": tr("różowa"), "00ffff": tr("błękitna")}


def _num(v, default=0.0) -> float:
    try:
        x = float(str(v).strip().strip("'\"").replace(",", "."))
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _pct(v) -> float:
    return round(min(100.0, max(0.0, v)), 3)


def is_whisperer(path) -> bool:
    """Czy plik tekstowy zawiera ustawienia K40 Whisperer."""
    try:
        with open(path, "rb") as f:
            return b"k40_whisperer_set" in f.read(4096)
    except OSError:
        return False


# ------------------------------------------------------------ K40 Whisperer
def _whisperer(text: str, src: str) -> list[Item]:
    d = {k: v.strip().strip("'\"") for k, v in SET.findall(text)}

    def n(key, default):
        return _num(d.get(key, default), default)

    inch = d.get("units", "mm").lower().startswith("in")
    size, speed = (25.4, 25.4 / 60) if inch else (1.0, 1.0)      # przy calach prędkość jest w calach na minutę
    known = n("show_power", 0) > 0
    out = []

    def add(desc, key, feed, notes=(), **kw):
        v = n(f"{key}_feed", feed / speed) * speed
        if v <= 0:
            return
        c = Cut(speed=round(v, 3), passes=min(100, max(1, int(n(f"{key}_passes", 1)))), **kw)
        c.max_power = c.min_power = _pct(n(f"{key}_power", 0.5) * n("max_power", 30)) if known else 20.0
        out.append(Item("material", {"material": "K40 Whisperer", "thickness": 0.0, "desc": desc, "cuts": [c]}, src, [
            *notes, *([] if known else [tr("moc (Whisperer jej nie zna, ustawiasz ją na maszynie)")])]))

    step = n("rast_step", 0.002) * 25.4                          # zawsze w calach
    fill = {"interval": round(min(10.0, max(0.01, step)), 4), "negative": n("negate", 0) > 0}
    up = [tr("grawerowanie od dołu do góry")] if n("engraveUP", 0) > 0 else []
    add(tr("Cięcie"), "Vcut", 10, mode="line")
    add(tr("Grawerowanie po linii"), "Veng", 20, mode="line")
    add(tr("Grawerowanie"), "Reng", 100, up, mode="fill", **{**fill, "negative": False})
    add(tr("Grawerowanie obrazów"), "Reng", 100, up, mode="image", **fill,
        dither="jarvis" if n("halftone", 0) > 0 else "threshold")

    dev, notes = new_device("m2"), []
    dev.name = "K40 (Whisperer)"
    dev.width, dev.height = (round(min(5000.0, max(10.0, n(k, v / size) * size)), 1)
                             for k, v in (("LaserXsize", 325), ("LaserYsize", 220)))
    dev.origin_right = n("HomeUR", 0) > 0
    for a, k in (("m2_scale_x", "LaserXscale"), ("m2_scale_y", "LaserYscale")):
        v = n(k, 1)
        setattr(dev, a, v if 0.5 <= v <= 2 else 1.0)
    b = d.get("board_name", "LASER-M2").upper().rsplit("-", 1)[-1]
    if b in BOARDS:
        dev.board = b
    else:
        notes.append(tr("nieznana płytka „{a}”, wpisano M2", a=d["board_name"]))
    if known and dev.board == "M3":
        dev.m2_power = "pwm"
    if n("rotary", 0) > 0:
        notes.append(tr("ustaw ręcznie oś obrotową"))
    out.append(Item("device", dev, src, notes))
    if (v := n("jog_step", 0) * size) > 0:
        out.append(Item("setting", ("step", round(v, 3)), src))
    return out


# ------------------------------------------------------------ RDWorks: Param.lib
def _library(text: str, src: str) -> list[Item]:
    cp = configparser.RawConfigParser(strict=False, delimiters=("=",), comment_prefixes=(), default_section="\0",
                                      allow_no_value=True)
    try:
        cp.read_string(text)
    except configparser.Error as e:
        raise ValueError(tr("uszkodzony plik ({e})", e=e)) from e
    out = []
    for name in cp.sections():
        s = cp[name]
        if "com_worktype" not in s and "com_speed" not in s:      # nagłówek z nazwą ostatnio wybranego wpisu
            continue
        c, notes = _lib_cut(s)
        cuts, kind = [c], {"line": tr("Cięcie"), "fill": tr("Grawerowanie"), "image": tr("Grawerowanie obrazów")}[c.mode]
        if _yes(s, "Eng_EnCut"):                                  # RDWorks po grawerowaniu obcina kontur
            q = Cut(mode="line", air=_yes(s, "EngCut_Blow"), overcut=max(0.0, _num(s.get("EngCut_Close"))),
                    on_delay=max(0.0, _num(s.get("EngCut_OnDelay"))), off_delay=max(0.0, _num(s.get("EngCut_OffDelay"))))
            _speed_power(q, s, "EngCut_", notes)
            q.laser2 = c.laser2
            cuts.append(q)
            kind = tr("Grawerowanie i cięcie")
        note = (s.get("Note") or "").strip()
        out.append(Item("material", {"material": name.strip() or tr("Bez nazwy"), "thickness": 0.0,
                                     "desc": f"{kind}: {note}" if note else kind, "cuts": cuts}, src,
                        list(dict.fromkeys(notes))))
    if not out:
        raise ValueError(tr("w pliku nie ma ustawień cięcia"))
    return out


def _yes(s, key: str) -> bool:
    return (s.get(key) or "").strip().lower() in ("yes", "1", "true")


def _speed_power(c: Cut, s, pre: str, notes: list[str]) -> None:
    v = _num(s.get(pre + "Speed"))
    if v > 0:
        c.speed = round(v, 4)
    else:
        notes.append(tr("prędkość, w pliku jest nieprawidłowa"))
    for k in ("", "2"):
        a, b = (_pct(_num(s.get(f"{pre}{m}{k or 1}"), 20)) for m in ("Pmin", "Pmax"))
        setattr(c, "min_power" + k, min(a, b))
        setattr(c, "max_power" + k, max(a, b))
    names = ("SpeedDefault", "PowerDefault") if pre == "COM_" else ("DefaultSpeed", "DefaultPower")
    if any(_yes(s, pre + k) for k in names):
        notes.append(tr("RDWorks brał moc lub prędkość domyślną sterownika, sprawdź wpisane wartości"))


def _lib_cut(s) -> tuple[Cut, list[str]]:
    notes: list[str] = []
    work = (s.get("COM_WorkType") or "cut").strip().lower()
    bmp = (s.get("COM_Type") or "").strip().lower() == "bmp"
    c = Cut(mode="image" if bmp else "fill" if work == "scan" else "line")
    _speed_power(c, s, "COM_", notes)
    c.air, c.laser2 = _yes(s, "COM_Blow"), _yes(s, "COM_EnLaser2")
    c.laser1 = _yes(s, "COM_EnLaser1") or not c.laser2
    if work not in ("scan", "cut"):
        notes.append(tr("tryb punktowy"))
    if _yes(s, "COM_EnZ"):
        notes.append(tr("ruch osi Z (przed {a:g} mm, po {b:g} mm)", a=_num(s.get("COM_ZDownPos")), b=_num(s.get("COM_ZUpPos"))))
    if c.mode == "line":
        c.overcut = max(0.0, _num(s.get("Cut_Close")))
        c.on_delay, c.off_delay = (max(0.0, _num(s.get(k))) for k in ("Cut_OnDelay", "Cut_OffDelay"))
        if _yes(s, "Cut_EnSew"):
            notes.append(tr("kompensacja szczeliny {v:g} mm, wpisz ją w warstwie", v=_num(s.get("Cut_SewWidth"))))
        if _yes(s, "Cut_ThroughMode") and (c.on_delay or c.off_delay):
            notes.append(tr("przebijanie na początku i końcu cięcia"))
        return c, notes
    c.interval = round(min(10.0, max(0.01, _num(s.get("Eng_Space"), 0.1) or 0.1)), 6)
    t = int(_num(s.get("Eng_Type"), 1))                           # poziomo w jedną, w obie strony, pionowo tak samo
    c.bidir, c.angle = t % 2 == 1, 90.0 if t in (2, 3) else 0.0
    c.negative = bmp and _yes(s, "Eng_Invert")
    if _yes(s, "Eng_EnSlope"):
        if bmp:
            notes.append(tr("stożek"))
        else:
            c.ramp = min(5.0, max(0.0, _num(s.get("Eng_SlopeLen"))))
    if _num(s.get("Eng_ThickFont")):
        notes.append(tr("korekta grubości linii {v:g}", v=_num(s.get("Eng_ThickFont"))))
    return c, notes


# ------------------------------------------------------------ RDWorks: projekt .rld
def _f64(d: bytes, i: int) -> float:
    v = struct.unpack_from("<d", d, i)[0]
    return v if math.isfinite(v) else math.nan


def _bad() -> ValueError:
    return ValueError(tr("program nie zna tej wersji projektu RDWorks. Zapisz w RDWorks bibliotekę parametrów i dodaj "
                         "plik Param.lib"))


def _check(c: Cut) -> Cut:
    """Bez sensownych liczb lepiej odmówić, niż wpisać przypadkową moc albo prędkość."""
    if not (0 < c.speed <= 5000 and all(0 <= p <= 100 for p in (c.min_power, c.max_power, c.min_power2, c.max_power2))):
        raise _bad()
    c.min_power, c.max_power = sorted((round(c.min_power, 3), round(c.max_power, 3)))
    c.min_power2, c.max_power2 = sorted((round(c.min_power2, 3), round(c.max_power2, 3)))
    c.speed = round(c.speed, 4)
    return c


def _gap(v: float) -> float:
    return round(v, 6) if 0.01 <= v <= 10 else 0.1


PALETTE = [bytes.fromhex(x) for x in ("0000ff", "ff0000", "00ff00")]


def _old_shift(d: bytes) -> int | None:
    """RDWorks do 8.01.24: tabela warstw co 619 bajtów, przesunięta o długość trzech nazw w nagłówku."""
    try:
        t = d[0xFE]
        f = d[0x129 + t]
        s = (t - 1) + (f - 8) + (d[0x12A + t + f] - 6)
        ok = d[0x191 + s:0x194 + s] == b"\0\0\0" and all(d[0x191 + s + 619 * k:][:3] == c for k, c in enumerate(PALETTE, 1))
        return s if ok else None
    except IndexError:
        return None


def _old_layers(d: bytes, s: int):
    i = 0x449C3 + s
    n = struct.unpack_from("<I", d, i)[0]
    if n > 512:
        raise _bad()
    i += 4
    for _ in range(n):
        bmp = d[i:i + 4] == b"\1\0\1\0"
        if not bmp and d[i:i + 4] != b"\0\0\0\0":
            raise _bad()
        r = i + 4
        mode = 0 if bmp else d[r + 0x124]
        c = Cut(mode="image" if bmp else "fill" if mode == 0 else "line", speed=_f64(d, r + 8), air=d[r + 0x30] > 0,
                min_power=_f64(d, r + 0x10), max_power=_f64(d, r + 0x18), min_power2=_f64(d, r + 0x20),
                max_power2=_f64(d, r + 0x28), laser2=d[r + 0x64] > 0)
        notes = [tr("tryb punktowy")] if mode == 2 else []
        if d[r + 0x68] or d[r + 0x6C]:
            notes.append(tr("RDWorks brał moc lub prędkość domyślną sterownika, sprawdź wpisane wartości"))
        if bmp:
            notes.append(tr("odstęp linii i kierunek, sprawdź je w warstwie"))
        elif mode == 0:
            c.bidir, c.interval = d[r + 0x134] > 0, _gap(_f64(d, r + 0x135))
        else:
            c.overcut, c.off_delay, c.on_delay = (round(v, 4) if 0 <= v <= 10000 else 0.0 for v in (
                _f64(d, r + k) for k in (0x18D, 0x195, 0x19D)))
            if d[r + 0x1A5]:
                notes.append(tr("kompensacja szczeliny, wpisz ją w warstwie"))
            if d[r + 0x1B3] and (c.on_delay or c.off_delay):
                notes.append(tr("przebijanie na początku i końcu cięcia"))
        yield d[r:r + 3].hex(), c, notes
        i += 479 if bmp else 621


def _new_layers(d: bytes):
    """Nowsze RDWorks: warstwy co 1151 bajtów, osobna tabela dla obrazów co 1009, użyte kolory tylko w obiektach."""
    p = d.find(PALETTE[0], 0, 20000)
    while p >= 0 and any(d[p + 1151 * k:p + 1151 * k + 3] != c for k, c in enumerate(PALETTE)):
        p = d.find(PALETTE[0], p + 1, 20000)
    a, b = p - 327, p - 327 + 256 * 1151 + 26
    if p < 0 or a < 1151 or len(d) < b + 256 * 1009 or any(d[b + 1009 * k + 159:][:3] != c for k, c in enumerate(PALETTE)):
        raise _bad()
    where = {}
    for k in range(-1, 256):
        where.setdefault(d[a + 1151 * k + 327:][:3], k)
    seen = []
    for m in re.finditer(rb"([\x01\x02])\0\1\0\0(?!\0\0)..\0\0(...)\0(?=(.{32}))", d[b + 256 * 1009:], re.S):
        key = m[1] == b"\2", m[2]
        x0, x1, y0, y1 = struct.unpack("<4d", m[3])               # ramka obiektu: odróżnia go od przypadkowych bajtów
        if not (-1e5 < x0 <= x1 < 1e5 and -1e5 < y0 <= y1 < 1e5) or key[0] and where.get(m[2], -1) < 0:
            continue
        if key not in seen and m[2] in where:
            seen.append(key)
    for bmp, col in seen:
        r, k = (b + 1009 * where[col] - 168, 1009 + 168) if bmp else (a + 1151 * where[col], 1151)
        mode = 0 if bmp else d[r + k]
        c = Cut(mode="image" if bmp else "fill" if mode == 0 else "line", speed=_f64(d, r + 335), min_power=_f64(d, r + 343),
                max_power=_f64(d, r + 351), air=d[r + 375] > 0)
        if d[r + 619]:
            c.passes = min(100, max(1, struct.unpack_from("<i", d, r + 623)[0]))
        if mode == 0:
            c.interval = _gap(_f64(d, r + k + (1 if bmp else 17)))
        notes = [tr("tryb punktowy")] if mode == 2 else []
        yield col.hex(), c, notes + ([tr("negatyw i kierunek, sprawdź je w warstwie")] if bmp else [])


def _project(d: bytes, src: str) -> list[Item]:
    s = _old_shift(d)
    out, names = [], {"line": tr("Cięcie"), "fill": tr("Grawerowanie"), "image": tr("Grawerowanie obrazów")}
    try:
        for n, (col, c, notes) in enumerate(_new_layers(d) if s is None else _old_layers(d, s), 1):
            desc = tr("warstwa {n}, {a}", n=n, a=COLORS.get(col, "#" + col))
            out.append(Item("material", {"material": Path(src).stem, "thickness": 0.0, "cuts": [_check(c)],
                                         "desc": f"{names[c.mode]} ({desc})"}, src, notes))
    except (struct.error, IndexError) as e:
        raise _bad() from e
    if not out:
        raise ValueError(tr("projekt RDWorks jest pusty"))
    return out


# ------------------------------------------------------------ wspólne
def _text(data: bytes) -> str:
    for enc in ("utf-16",) if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1250"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def read_bytes(data: bytes, name: str) -> list[Item] | None:
    """None: to nie jest plik z tych programów."""
    if data.startswith(RLD):
        return _project(data, name)
    if b"k40_whisperer_set" in data[:4096]:
        return _whisperer(_text(data), name)
    wide = data[:2] in (b"\xff\xfe", b"\xfe\xff")
    if wide or re.search(rb"^\s*COM_(Speed|WorkType)\s*=", data[:200_000], re.M | re.I):
        text = _text(data)
        if not wide or re.search(r"^\s*COM_(Speed|WorkType)\s*=", text, re.M | re.I):
            return _library(text, name)
    return None


def _places() -> list[Path]:
    """Foldery, w których RDWorks i K40 Whisperer trzymają ustawienia."""
    out = [Path.home() / "k40_whisperer.txt"]
    roots = [Path(p) for p in ("C:/", "D:/", os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")) if p]
    for r in roots:
        try:
            out += sorted(q / "Param.lib" for q in r.glob("RDWorks*"))
        except OSError:
            continue
    return out


def find_local() -> list[Path]:
    out = []
    for p in _places():
        try:
            if p.is_file():
                out.append(p)
        except OSError:
            continue
    return out
