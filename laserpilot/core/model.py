"""Model dokumentu: kształty, warstwy, projekt (zapis .lpr = JSON)."""
from __future__ import annotations

import base64
import copy
import json
import math
from dataclasses import asdict, dataclass, field, fields

from ..i18n import tr
from . import geometry as g

PALETTE = ["#000000", "#0000FF", "#FF0000", "#00E000", "#D0D000", "#FF8000", "#00E0E0",
           "#FF00FF", "#B4B4B4", "#0000A0", "#A00000", "#00A000", "#A0A000", "#C08000",
           "#00A0FF", "#A000A0", "#808080", "#7D87B9", "#BB7784", "#4A6FE3", "#D33F6A",
           "#8CD78C", "#F0B98D", "#F6C4E1", "#FA9ED4", "#500A78", "#B45A00", "#004754",
           "#86FA88", "#FFDB66"]
TOOL_COLORS = ["#F36926", "#0C96D9"]       # T1, T2 - nigdy nie trafiają na maszynę
TOOL_BASE = 30


def layer_color(i: int) -> str:
    return TOOL_COLORS[i - TOOL_BASE] if i >= TOOL_BASE else PALETTE[i % len(PALETTE)]


def color_rgb(i: int) -> tuple[int, int, int]:
    c = layer_color(i)
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


MODES = {"line": tr("Linia"), "fill": tr("Wypełnienie"), "offset": tr("Wypełnienie offsetem"),
         "image": tr("Obraz")}
DITHERS = {"threshold": tr("Próg"), "atkinson": "Atkinson", "floyd": "Floyd-Steinberg",
           "jarvis": "Jarvis", "stucki": "Stucki", "sierra": "Sierra", "ordered": "Bayer",
           "halftone": tr("Raster (halftone)"), "newsprint": tr("Gazetowy"), "random": tr("Szum"),
           "gray": tr("Skala szarości")}


@dataclass
class Cut:
    """Ustawienia jednego przebiegu (podwarstwy)."""
    mode: str = "line"
    speed: float = 20.0
    max_power: float = 30.0
    min_power: float = 15.0
    laser1: bool = True
    laser2: bool = False
    max_power2: float = 30.0
    min_power2: float = 15.0
    laser3: bool = False
    max_power3: float = 30.0
    min_power3: float = 15.0
    laser4: bool = False
    max_power4: float = 30.0
    min_power4: float = 15.0
    passes: int = 1
    z_offset: float = 0.0              # ognisko niżej o tyle mm (w głąb materiału)
    z_step: float = 0.0                # i jeszcze niżej z każdym przejściem
    air: bool = True
    ppi: int = 400                     # impulsy na cal (tylko GCC)
    const_power: bool = False          # stała moc M3 zamiast dynamicznej M4 (tylko GRBL)
    output: bool = True
    # linia
    kerf: float = 0.0
    perf: bool = False
    perf_on: float = 1.0
    perf_off: float = 1.0
    tabs: int = 0
    tab_size: float = 0.5
    tab_spacing: float = 0.0           # >0: mostek co tyle mm obwodu zamiast stałej liczby
    lead_in: float = 0.0
    lead_out: float = 0.0
    overcut: float = 0.0
    on_delay: float = 0.0
    off_delay: float = 0.0
    # wypełnienie / obraz
    interval: float = 0.1
    angle: float = 0.0
    angle_inc: float = 0.0
    crosshatch: bool = False
    bidir: bool = True
    fill_group: str = "all"            # all | shape
    ramp: float = 0.0                  # stożek: na takim odcinku od wzoru moc rośnie z min. do maks. [mm]
    ramp_outer: bool = False           # stożek także przy zewnętrznej krawędzi (ramce)
    dither: str = "jarvis"
    negative: bool = False
    halftone_lpi: float = 40.0
    halftone_angle: float = 22.5

    @classmethod
    def from_dict(cls, d: dict) -> "Cut":
        ok = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in ok})

    def laser(self, n: int) -> tuple[bool, float, float]:
        """Laser n (1-4): czy włączony, moc minimalna i maksymalna."""
        k = "" if n == 1 else str(n)
        a, b = getattr(self, "min_power" + k), getattr(self, "max_power" + k)
        return getattr(self, f"laser{n}"), min(a, b), max(a, b)


@dataclass
class Layer:
    index: int
    cuts: list[Cut] = field(default_factory=lambda: [Cut()])
    name: str = ""
    output: bool = True
    show: bool = True
    priority: int = 0

    @property
    def title(self) -> str:
        return self.name or (f"T{self.index - TOOL_BASE + 1}" if self.is_tool
                             else f"C{self.index:02d}")

    @property
    def is_tool(self) -> bool:
        return self.index >= TOOL_BASE

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Layer":
        return cls(d["index"], [Cut.from_dict(c) for c in d["cuts"]] or [Cut()], d.get("name", ""),
                   d.get("output", True), d.get("show", True), d.get("priority", 0))


MARKS = ("tabs", "start")               # ręczne mostki i początki cięcia: punkty na konturze w układzie kształtu


class Shape:
    """kind: rect | ellipse | polygon | path | text | image | group.

    p - parametry zależne od rodzaju; m - macierz do układu dokumentu.
    Dane w p traktujemy jako niezmienne (undo współdzieli je między kopiami).
    """
    __slots__ = ("kind", "layer", "m", "p", "children", "locked", "power", "order", "_cache")

    def __init__(self, kind, layer=0, m=g.IDENT, p=None, children=None, locked=False,
                 power=100.0, order=0):
        self.kind, self.layer, self.m = kind, layer, tuple(map(float, m))
        self.p = p or {}
        self.children: list[Shape] = children or []
        self.locked = locked
        self.power = power                 # skalowanie mocy tego kształtu [%]
        self.order = order                 # priorytet wycinania
        self._cache = None

    # -------------------------------------------------------- konstruktory
    @staticmethod
    def rect(x, y, w, h, r=0.0, layer=0):
        return Shape("rect", layer, g.translate(x + w / 2, y + h / 2), {"w": w, "h": h, "r": r})

    @staticmethod
    def ellipse(cx, cy, rx, ry, layer=0):
        return Shape("ellipse", layer, g.translate(cx, cy), {"rx": rx, "ry": ry})

    @staticmethod
    def polygon(cx, cy, r, n=6, star=0.0, layer=0):
        return Shape("polygon", layer, g.translate(cx, cy), {"n": n, "r": r, "star": star})

    @staticmethod
    def path_shape(path, layer=0, m=g.IDENT):
        return Shape("path", layer, m, {"path": path})

    @staticmethod
    def from_rings(rings, layer=0):
        return Shape.path_shape(g.rings_to_path(rings), layer)

    @staticmethod
    def group(children):
        return Shape("group", children[0].layer if children else 0, children=list(children))

    @staticmethod
    def image(png: bytes, w, h, cx=0.0, cy=0.0, layer=0):
        return Shape("image", layer, g.translate(cx, cy), {
            "png": png, "w": w, "h": h, "brightness": 0, "contrast": 0, "gamma": 1.0,
            "invert": False})

    # -------------------------------------------------------- geometria
    def path(self):
        """Ścieżka w układzie lokalnym."""
        p = self.p
        if self.kind == "rect":
            return g.rect_path(p["w"], p["h"], p.get("r", 0))
        if self.kind == "ellipse":
            return g.ellipse_path(p["rx"], p["ry"])
        if self.kind == "polygon":
            return g.polygon_path(int(p["n"]), p["r"], p.get("star", 0))
        if self.kind == "path":
            return p["path"]
        if self.kind == "text":
            if self._cache is None:
                from .text import text_path
                self._cache = text_path(p)
            return self._cache
        if self.kind == "image":
            return g.rect_path(p["w"], p["h"])
        return ()

    def set_param(self, **kw):
        self.p = {**self.p, **kw}
        self._cache = None

    def set_marks(self, kind: str, pts) -> None:
        """Mostki albo punkty startu (układ kształtu). Nie zmieniają obrysu, więc pamięć podręczna zostaje."""
        p = {k: v for k, v in self.p.items() if k != kind}
        if pts:
            p[kind] = tuple((float(x), float(y)) for x, y in pts)
        self.p = p

    def take_marks(self, src: "Shape", m=g.IDENT) -> "Shape":
        """Przejmuje mostki i punkty startu z kształtu, z którego powstał ten."""
        for k in MARKS:
            if src.p.get(k):
                self.set_marks(k, [g.apply(m, *q) for q in src.p[k]])
        return self

    def world_path(self):
        return g.transform_path(self.path(), self.m)

    def leaves(self, m=g.IDENT):
        """(kształt, macierz do dokumentu) dla wszystkich nie-grup."""
        if self.kind == "group":
            mm = g.mul(m, self.m)
            for c in self.children:
                yield from c.leaves(mm)
        else:
            yield self, g.mul(m, self.m)

    def bbox(self):
        polys = []
        for s, m in self.leaves():
            polys.extend(a for a, _ in g.flatten(s.path(), m, 0.1))
        return g.bounds(polys)

    def transform(self, m):
        self.m = g.mul(m, self.m)

    def set_layer(self, i):
        self.layer = i
        for c in self.children:
            c.set_layer(i)

    def clone(self) -> "Shape":
        s = Shape(self.kind, self.layer, self.m, self.p, [c.clone() for c in self.children],
                  self.locked, self.power, self.order)
        s._cache = self._cache
        return s

    # -------------------------------------------------------- zapis
    def to_dict(self) -> dict:
        d = {"kind": self.kind, "layer": self.layer, "m": list(self.m)}
        if self.p:
            d["p"] = {k: ("b64:" + base64.b64encode(v).decode() if isinstance(v, bytes) else v)
                      for k, v in self.p.items()}
        if self.children:
            d["children"] = [c.to_dict() for c in self.children]
        if self.locked:
            d["locked"] = True
        if self.power != 100:
            d["power"] = self.power
        if self.order:
            d["order"] = self.order
        return d

    @classmethod
    def from_dict(cls, d) -> "Shape":
        p = {}
        for k, v in d.get("p", {}).items():
            if isinstance(v, str) and v.startswith("b64:"):
                v = base64.b64decode(v[4:])
            elif k == "path":
                v = tuple((bool(c), tuple(st), tuple(tuple(s) for s in segs)) for c, st, segs in v)
            elif k in MARKS:
                v = tuple((float(q[0]), float(q[1])) for q in v)
            p[k] = v
        return cls(d["kind"], d.get("layer", 0), d.get("m", g.IDENT), p,
                   [cls.from_dict(c) for c in d.get("children", [])], d.get("locked", False),
                   d.get("power", 100.0), d.get("order", 0))


DEFAULT_OPT = {
    "inner_first": True, "reduce_travel": True, "best_start": True, "chain": True,
    "remove_overlaps": False, "by_priority": True, "tolerance": 0.02,
}


class Document:
    defaults: dict[int, Layer] = {}        # ustawienia warstw w nowych projektach (wybór użytkownika)
    default_opt: dict = {}

    def __init__(self):
        self.shapes: list[Shape] = []
        self.layers: dict[int, Layer] = {}
        self.layer_order: list[int] = []
        self.notes = ""
        self.start_from = "absolute"       # absolute | current | origin
        self.job_origin = (0, 0)           # 0..2, 0..2 : kolumna i wiersz kropki
        self.optimize = {**DEFAULT_OPT, **self.default_opt}
        self.variables = {"serial": 1, "serial_inc": 1, "csv": [], "row": 0}
        self.path = ""
        self.dirty = False
        self._undo: list = []
        self._redo: list = []

    # -------------------------------------------------------- warstwy
    def layer(self, i: int) -> Layer:
        if i not in self.layers:
            self.layers[i] = copy.deepcopy(self.defaults[i]) if i in self.defaults \
                else Layer(i, output=i < TOOL_BASE)
            self.layer_order.append(i)
        return self.layers[i]

    def used_layers(self) -> list[int]:
        used = {s.layer for sh in self.shapes for s, _ in sh.leaves()}
        for i in sorted(used):
            if i not in self.layers:
                self.layer(i)
        return [i for i in self.layer_order if i in used]

    # -------------------------------------------------------- undo
    def _snap(self):
        return ([s.clone() for s in self.shapes],
                {k: copy.deepcopy(v) for k, v in self.layers.items()}, list(self.layer_order))

    def checkpoint(self):
        """Wywołaj PRZED zmianą."""
        self._undo.append(self._snap())
        del self._undo[:-100]
        self._redo.clear()
        self.dirty = True

    def _restore(self, snap):
        self.shapes, self.layers, self.layer_order = snap

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self._snap())
        self._restore(self._undo.pop())
        self.dirty = True
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self._snap())
        self._restore(self._redo.pop())
        self.dirty = True
        return True

    # -------------------------------------------------------- zapis
    def to_dict(self) -> dict:
        return {"format": "LaserPilot", "version": 1,
                "layers": [self.layers[i].to_dict() for i in self.layer_order],
                "shapes": [s.to_dict() for s in self.shapes], "notes": self.notes,
                "start_from": self.start_from, "job_origin": list(self.job_origin),
                "optimize": self.optimize, "variables": self.variables}

    def save(self, path: str) -> None:
        import os
        data = json.dumps(self.to_dict(), ensure_ascii=False)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, path)              # awaria w trakcie zapisu nie niszczy projektu
        self.path, self.dirty = path, False

    @classmethod
    def from_dict(cls, d) -> "Document":
        if d.get("format") != "LaserPilot":
            raise ValueError(tr("To nie jest projekt LaserPilot."))
        doc = cls()
        for ld in d["layers"]:
            la = Layer.from_dict(ld)
            doc.layers[la.index] = la
            doc.layer_order.append(la.index)
        doc.shapes = [Shape.from_dict(s) for s in d["shapes"]]
        doc.notes = d.get("notes", "")
        doc.start_from = d.get("start_from", "absolute")
        doc.job_origin = tuple(d.get("job_origin", (0, 0)))
        doc.optimize = {**DEFAULT_OPT, **d.get("optimize", {})}
        doc.variables.update(d.get("variables", {}))
        return doc

    @classmethod
    def load(cls, path: str) -> "Document":
        with open(path, encoding="utf-8") as f:
            doc = cls.from_dict(json.load(f))
        doc.path = path
        return doc

    def bbox(self, shapes=None):
        bbs = [b for s in (self.shapes if shapes is None else shapes) if (b := s.bbox())]
        if not bbs:
            return None
        return (min(b[0] for b in bbs), min(b[1] for b in bbs),
                max(b[2] for b in bbs), max(b[3] for b in bbs))


def matrix_angle(m) -> float:
    return math.degrees(math.atan2(m[1], m[0]))
