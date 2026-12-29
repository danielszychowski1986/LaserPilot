"""Ustawienia z LightBurna: materiały, warstwy, maszyny, preferencje i parametry sterownika.

Czyta .clb, .lbrn/.lbrn2, prefs.ini/.lbprefs, .lbdev, .lbset i pakiety .lbzip. Rodzaj pliku poznaje po
zawartości, nie po rozszerzeniu. Pliki LightBurna są tylko odczytywane. LightBurn zapisuje wyłącznie
wartości inne niż domyślne, dlatego brak pola oznacza wartość domyślną LightBurna, a nie naszą.
Wartości domyślne: opis CUT_PARAMS opublikowany przez autora LightBurna na forum.
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..core.devices import Device, from_lightburn, lightburn_dir
from ..core.model import Cut, Layer
from ..i18n import tr

SETTINGS_EXT = (".clb", ".lbzip", ".lbdev", ".lbprefs", ".lbset", ".lib", ".rld")      # dwa ostatnie: RDWorks
MODES = {"cut": "line", "scan": "fill", "offset": "offset", "image": "image", "scanimage": "image",
         "tool": "line", "scan+cut": "fill", "scanthencut": "fill"}
DITHER = {"threshold": "threshold", "ordered": "ordered", "atkinson": "atkinson", "dither": "floyd",
          "dithered": "floyd", "stucki": "stucki", "jarvis": "jarvis", "halftone": "halftone",
          "newsprint": "newsprint", "sketch": "jarvis", "grayscale": "gray", "3dslice": "gray"}
MAX_FILE, MAX_ZIP = 100_000_000, 300_000_000


@dataclass
class Item:
    """Jedna rzecz do przeniesienia."""
    kind: str                  # material | layer | device | setting | params | info
    data: object
    source: str = ""
    notes: list[str] = field(default_factory=list)      # czego nie da się przenieść


# ------------------------------------------------------------ ustawienia cięcia
class _P:
    """Pola LightBurna bez względu na wielkość liter i zapis (XML: tekst, JSON: liczby)."""

    def __init__(self, d: dict):
        self.d = {str(k).lower(): v for k, v in d.items()}

    def num(self, key: str, default=0.0) -> float:
        v = self.d.get(key.lower())
        if isinstance(v, str) and v.strip().lower() in ("true", "false"):
            return float(v.strip().lower() == "true")
        try:
            x = float(v)
        except (TypeError, ValueError):
            return default
        return round(x, 6) if math.isfinite(x) else default

    def on(self, *keys: str, default=False) -> bool:
        for k in keys:
            if k.lower() in self.d:
                return self.num(k) > 0
        return default

    def text(self, key: str) -> str:
        v = self.d.get(key.lower())
        return v.strip() if isinstance(v, str) else ""


def _cut(p: _P, typ: str) -> tuple[Cut, list[str]]:
    lost: list[str] = []
    t = typ.lower()
    c = Cut(mode=MODES.get(t, "line"))
    if t not in MODES:
        lost.append(tr("nieznany tryb „{t}”, wpisano Linię", t=typ))
    if t in ("scan+cut", "scanthencut"):
        lost.append(tr("stary tryb „wypełnij i wytnij”: dodaj podwarstwę z linią"))
    c.speed = p.num("speed", 100) if p.num("speed", 100) > 0 else 100.0
    pw = {k: min(100.0, max(0.0, p.num(k, 20))) for k in ("minPower", "maxPower", "minPower2", "maxPower2")}
    c.max_power, c.max_power2 = pw["maxPower"], pw["maxPower2"]
    const = p.on("forceConstantPower")
    c.min_power = c.max_power if const else pw["minPower"]
    c.const_power = bool(const)
    c.min_power2 = c.max_power2 if const else pw["minPower2"]
    c.laser1, c.laser2 = p.on("enableLaser1", default=True), p.on("enableLaser2")
    c.passes = max(1, int(p.num("numPasses", 1)))
    c.air = p.on("runBlower", default=True)
    c.output = p.on("suboutput", default=True)
    if p.on("enablePPI") and p.num("PPI", 200) > 0:
        c.ppi = int(p.num("PPI", 200))
        lost.append(tr("PPI działa tylko w laserze GCC"))
    if p.on("defaultPower1", "defaultPower2") or p.on("defaultSpeed"):
        lost.append(tr("LightBurn brał moc lub prędkość domyślną maszyny, sprawdź wpisane wartości"))
    if p.on("overrideFrequency"):
        lost.append(tr("częstotliwość lasera {v:g} Hz", v=p.num("frequency", 20000)))
    if p.on("blowerSpeedOverride"):
        lost.append(tr("siła nadmuchu {v:g} %", v=p.num("blowerSpeedPercent", 100)))
    c.z_offset, c.z_step = (min(100.0, max(-100.0, p.num(k))) for k in ("zOffset", "zPerPass"))
    if c.z_offset or c.z_step:
        lost.append(tr("kierunek osi Z, sprawdź go na maszynie (tu plus to ostrość niżej, w głąb materiału)"))
    if p.num("uOffset"):
        lost.append(f'{tr("przesunięcie osi U")}: {p.num("uOffset"):g} mm')
    if p.on("dotMode"):
        lost.append(tr("tryb punktowy"))
    if p.on("useDotCorrection") and p.num("dotWidth"):
        lost.append(tr("korekta szerokości plamki {v:g} mm", v=p.num("dotWidth")))

    c.interval = p.num("interval", 0) or (25.4 / p.num("dpi") if p.num("dpi") > 0 else 0.1)
    c.interval = round(min(10.0, max(0.01, c.interval)), 6)
    c.angle, c.angle_inc = p.num("angle"), p.num("anglePerPass")
    c.crosshatch, c.bidir = p.on("crossHatch"), p.on("bidir", "biDirectional", default=True)
    c.negative = p.on("negative")
    c.halftone_lpi = p.num("cellsPerInch", 50) if p.num("cellsPerInch", 50) > 0 else 50.0
    c.halftone_angle = p.num("halftoneAngle", 22.5)
    opt = p.text("scanOpt").lower()
    if opt in ("individual", "bygroup"):
        c.fill_group = "shape"
    dm = p.text("ditherMode").lower()
    if dm:
        c.dither = DITHER.get(dm, "jarvis")

    if c.mode == "line":
        c.kerf = p.num("kerf")
        c.perf = p.on("perforate")
        if c.perf:
            c.perf_on, c.perf_off = p.num("perfLen", 0.1) or 0.1, p.num("perfSkip", 0.1) or 0.1
        c.overcut = max(0.0, p.num("overcut"))
        ln = max(0.0, p.num("leadLength"))
        c.lead_in = ln if p.on("doLeadIn", "leadIn") else 0.0
        c.lead_out = ln if p.on("doLeadOut", "leadOut") else 0.0
        if c.lead_in or c.lead_out:
            lost.append(tr("wejście i wyjście będzie linią pod kątem 45°"))
        start = p.on("enableCutThroughStart", "enableCutThrough")
        end = p.on("enableCutThroughEnd", "enableCutThrough")
        c.on_delay = max(0.0, p.num("startDelay")) if start else 0.0
        c.off_delay = max(0.0, p.num("endDelay")) if end else 0.0
        if (start or end) and p.num("throughPower"):
            lost.append(tr("osobna moc przebijania {v:g} %", v=p.num("throughPower")))
        if p.num("rampLength"):
            lost.append(tr("rampa mocy {v:g} mm", v=p.num("rampLength")))
        if p.on("tabsEnabled"):
            _tabs(p, c, lost)
    else:
        if c.mode == "fill":
            c.ramp, c.ramp_outer = min(20.0, max(0.0, p.num("rampLength"))), p.on("rampOuter")
        elif p.num("rampLength"):
            lost.append(tr("rampa mocy {v:g} mm", v=p.num("rampLength")))
        if opt == "bygroup" and c.mode != "image":
            lost.append(tr("wypełnianie grupami zamieniono na „każdy kształt osobno”"))
        if p.on("floodFill"):
            lost.append(tr("wypełnianie obszarami (flood fill)"))
        if c.mode == "image":
            if p.on("passThrough"):
                lost.append(tr("obraz bez przeliczania (pass-through)"))
            if dm and (dm not in DITHER or dm in ("sketch", "3dslice")):
                lost.append(tr("metoda rastrowania „{t}”", t=p.text("ditherMode")))
    return c, lost


def _tabs(p: _P, c: Cut, lost: list[str]) -> None:
    if p.on("manualTabs", default=True):
        lost.append(tr("mostki rozmieszczone ręcznie: ustaw je narzędziem „Mostki i początek cięcia”"))
        return
    c.tab_size = p.num("tabSize", 0.5) or 0.5
    if p.on("tabsUseSpacing", default=True):
        c.tab_spacing = max(0.0, p.num("tabSpacing", 50))
        if p.on("limitMaxTabs"):
            lost.append(tr("limit mostków na kształt: {v:g}", v=p.num("tabCountMax")))
    else:
        c.tabs = min(100, max(0, int(p.num("tabCount", 0))))
    if p.on("skipInnerTabs"):
        lost.append(tr("mostki będą też na otworach wewnętrznych"))
    if p.num("tabCutPower"):
        lost.append(tr("nacinanie mostków mocą {v:g} %", v=p.num("tabCutPower")))


@dataclass
class LbLayer:
    layer: Layer
    image: bool
    lost: list[str]
    factory: bool              # nic nie zmieniono względem ustawień fabrycznych LightBurna


def _xml(el) -> dict:
    return {c.tag: c.get("Value") for c in el if c.get("Value") is not None}


def _layer(d: dict, typ: str, subs: list[tuple[dict, str]]) -> LbLayer:
    p = _P(d)
    i = max(0, int(p.num("index")))
    c, lost = _cut(p, typ)
    cuts = [c]
    for sd, st in subs:
        sc, sl = _cut(_P(sd), st)
        cuts.append(sc)
        lost += [x for x in sl if x not in lost]
    rep = min(50, max(1, int(p.num("globalRepeat", 1))))
    if rep > 1:
        if len(cuts) == 1:
            c.passes *= rep
        else:
            cuts = [deepcopy(q) for _ in range(rep) for q in cuts]
    la = Layer(i, cuts, priority=-int(p.num("priority")))
    la.output = p.on("doOutput", "output", default=True) and typ.lower() != "tool"
    la.show = not p.on("hide")
    if p.text("name") not in ("", f"C{i:02d}", f"T{i - 29}"):
        la.name = p.text("name")
    ref = _cut(_P({"ditherMode": "stucki"}), typ)[0]
    same = [ref] == cuts or [Cut(**{**asdict(ref), "dither": Cut().dither})] == cuts
    return LbLayer(la, c.mode == "image", lost, same and not lost and not la.name)


def layer_from_xml(el) -> LbLayer:
    return _layer(_xml(el), el.get("type", "Cut"), [(_xml(s), s.get("type", "Cut")) for s in el.findall("SubLayer")])


def _layer_from_json(d: dict) -> LbLayer:
    subs = next((v for k, v in d.items() if k.lower().startswith("sublayer") and isinstance(v, list)), [])
    return _layer(d, str(d.get("type", "Cut")),
                  [(s, str(s.get("type", "Cut"))) for s in subs if isinstance(s, dict)])


def project_layers(root) -> list[LbLayer]:
    return [layer_from_xml(el) for el in root if el.tag in ("CutSetting", "CutSetting_Img")]


# ------------------------------------------------------------ pliki
def _library(root, src: str) -> list[Item]:
    out = []
    for mat in root.iter("Material"):
        for en in mat.iter("Entry"):
            ls = [layer_from_xml(c) for c in en if c.tag.startswith("CutSetting")]
            if not ls:
                continue
            try:
                th = float(en.get("Thickness", "-1") or -1)
            except ValueError:
                th = -1.0
            title, desc = (en.get("NoThickTitle") or "").strip(), (en.get("Desc") or "").strip()
            if th <= 0 and title:
                desc = f"{title}: {desc}" if desc else title
            out.append(Item("material", {
                "material": (mat.get("name") or "").strip() or tr("Bez nazwy"),
                "thickness": round(th, 4) if th > 0 else 0.0, "desc": desc,
                "cuts": [c for q in ls for c in q.layer.cuts]}, src,
                list(dict.fromkeys(x for q in ls for x in q.lost))))
    return out


def _walk(o, key=""):
    """Wszystkie zagnieżdżone wartości wraz z nazwą pola."""
    yield key, o
    if isinstance(o, dict):
        for k, v in o.items():
            yield from _walk(v, str(k))
    elif isinstance(o, list):
        for v in o:
            if isinstance(v, (dict, list, str)):
                yield from _walk(v, key)


def _is_device(d) -> bool:
    k = {str(x).lower() for x in d} if isinstance(d, dict) else ()
    return "width" in k and "height" in k and bool({"displayname", "mirrorx"} & set(k))


def _device_layers(d, src: str) -> list[Item]:
    out = []
    for _, v in _walk(d):
        if isinstance(v, list) and v and all(isinstance(x, dict) and "maxPower" in x and "type" in x for x in v):
            for x in v:
                q = _layer_from_json(x)
                if not q.factory and q.layer.index < 30:
                    out.append(Item("layer", q, src, q.lost))
    return out


def _prefs(d, src: str) -> list[Item]:
    out: list[Item] = []
    devs = [v for _, v in _walk(d) if _is_device(v)]
    for x in devs:
        dev, notes = from_lightburn(x)
        out.append(Item("device", dev, src, notes))
    layers = _device_layers(d, src)
    if layers:
        out += layers
    elif isinstance(d, dict) and d.get("CutList"):
        out.append(Item("info", tr("Warstwy: w LightBurnie są same ustawienia fabryczne, "
                                   "nie ma czego przenosić."), src))
    if not isinstance(d, dict):
        return out
    p = _P(d)
    for k, lb, lo, hi in (("grid", "GridSpacing", 0.1, 500), ("snap", "GridSnap", 0.001, 100),
                          ("jog", "MoveJogSpeed", 0.1, 2000)):
        if lo <= p.num(lb) <= hi:
            out.append(Item("setting", (k, p.num(lb)), src))
    if p.text("DefaultFontName"):
        out.append(Item("setting", ("font", p.text("DefaultFontName")), src))
    if any(str(k).startswith("Optimize_") for k in d):
        out.append(Item("setting", ("optimize", {
            "inner_first": p.on("Optimize_InnerToOuter", default=True),
            "reduce_travel": p.on("Optimize_ReduceTravel", default=True),
            "best_start": p.on("Optimize_OptimalEntryPoint", default=True),
            "remove_overlaps": p.on("Optimize_RemoveOverlaps"),
            "by_priority": p.num("Optimize_ByPriority", 0) >= 0}), src))      # -1 = nieużywane
    return out


def _params(d: dict, src: str) -> Item:
    """Parametry sterownika. Przenosimy tylko te, których jednostki są pewne (mm, mm/s, %)."""
    from ..ruida.params import PARAMS
    known = {q.addr: q for q in PARAMS if q.unit != "raw"}
    vals, other = {}, []
    for s in d["Settings"]:
        try:
            a, v = int(str(s["ID"]), 16), s["Value"]
        except (KeyError, TypeError, ValueError):
            continue
        num = isinstance(v, (int, float)) and not isinstance(v, bool)
        if num and v < -1000:
            continue                                         # sterownik nie zna tego parametru
        if a in known and num and v >= 0:
            vals[a] = float(v)
        else:
            other.append((str(s.get("Desc", hex(a))), v))
    return Item("params", {"values": vals, "other": other}, src)


def read_bytes(data: bytes, name: str) -> list[Item]:
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if data[:2] == b"PK":
        return _bundle(data, name)
    from . import others
    if out := others.read_bytes(data, name):
        return out
    if head[:1] == b"<":
        try:
            root = ET.fromstring(data)
        except ET.ParseError as e:
            raise ValueError(tr("uszkodzony plik ({e})", e=e)) from e
        if root.tag == "LightBurnLibrary":
            return _library(root, name)
        if root.tag == "LightBurnProject":
            return [Item("layer", q, name, q.lost) for q in project_layers(root) if q.layer.index < 30]
    elif head[:1] in (b"{", b"["):
        try:
            d = json.loads(data.decode("utf-8-sig", "replace"))
        except (ValueError, RecursionError) as e:
            raise ValueError(tr("uszkodzony plik ({e})", e=e)) from e
        if isinstance(d, dict) and isinstance(d.get("Settings"), list) and not _is_device(d):
            return [_params(d, name)]
        if out := _prefs(d, name):
            return out
    raise ValueError(tr("to nie jest plik ustawień, który program zna"))


def _bundle(data: bytes, name: str) -> list[Item]:
    """Pakiet .lbzip: kilka plików LightBurna w jednym archiwum."""
    out, skipped, total = [], [], 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for i in z.infolist()[:5000]:
                if i.is_dir():
                    continue
                total += i.file_size
                if i.file_size > MAX_FILE or total > MAX_ZIP:
                    raise ValueError(tr("pakiet jest zbyt duży"))
                short = i.filename.replace("\\", "/").rsplit("/", 1)[-1]
                try:
                    b = z.read(i)
                    if b[:2] == b"PK":
                        raise ValueError
                    out += read_bytes(b, short)
                except ValueError:
                    skipped.append(short)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, OSError) as e:
        raise ValueError(tr("uszkodzony plik ({e})", e=e)) from e
    if not out:
        raise ValueError(tr("w pakiecie nie ma ustawień, które program zna"))
    if skipped:
        out.append(Item("info", tr("Pominięte pliki z pakietu: {a}", a=", ".join(skipped[:12])), name))
    return out


def read(path) -> list[Item]:
    p = Path(path)
    if p.stat().st_size > MAX_FILE:
        raise ValueError(tr("plik jest zbyt duży"))
    return read_bytes(p.read_bytes(), p.name)


def find_local() -> list[Path]:
    """Pliki LightBurna na tym komputerze: preferencje i biblioteki, o których w nich mowa."""
    base = lightburn_dir()
    prefs = base / "prefs.ini"
    if not prefs.is_file():
        return []
    libs = sorted(base.glob("*.clb"))
    try:
        d = json.loads(prefs.read_text(encoding="utf-8-sig", errors="replace"))
        for k, v in _walk(d):
            if not isinstance(v, str) or not v.strip() or "\0" in v:
                continue
            q = Path(v.strip())
            if v.lower().endswith(".clb"):
                libs.append(q)
            elif k in ("LastLibraryPath", "LastMachineSettingsPath") and q.is_absolute() and q.is_dir():
                libs += sorted(q.glob("*.clb" if k == "LastLibraryPath" else "*.lbset"))
    except (OSError, ValueError, RecursionError):
        pass
    seen, out = set(), [prefs]
    for q in libs:
        try:
            key = os.path.normcase(q.resolve())
            if key not in seen and q.is_file():
                seen.add(key)
                out.append(q)
        except OSError:
            continue
    return out
