"""Import DXF (ezdxf): wszystkie krzywe, bloki, teksty; kolory/warstwy -> warstwy."""
from __future__ import annotations

import ezdxf
from ezdxf import colors, path as xpath
from ezdxf.addons.drawing.properties import RenderContext

from ..i18n import tr
from ..core import geometry as g
from ..core.model import Shape
from . import nearest_layer

# jednostki $INSUNITS -> mm
UNITS = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0, 8: 25.4e-6, 9: 0.0254, 10: 914.4}


def _convert(p, k: float):
    subs = []
    for sp in p.sub_paths():
        st = (sp.start.x * k, -sp.start.y * k)
        segs = []
        cur = sp.start
        for c in sp.commands():
            e = (c.end.x * k, -c.end.y * k)
            if c.type == xpath.Command.LINE_TO:
                segs.append(e)
            elif c.type == xpath.Command.CURVE4_TO:
                segs.append((c.ctrl1.x * k, -c.ctrl1.y * k, c.ctrl2.x * k, -c.ctrl2.y * k) + e)
            elif c.type == xpath.Command.CURVE3_TO:
                a = cur + (c.ctrl - cur) * (2 / 3)
                b = c.end + (c.ctrl - c.end) * (2 / 3)
                segs.append((a.x * k, -a.y * k, b.x * k, -b.y * k) + e)
            cur = c.end
        if not segs:
            continue
        closed = abs(segs[-1][-2] - st[0]) + abs(segs[-1][-1] - st[1]) < 1e-6
        if closed and len(segs[-1]) == 2 and len(segs) > 1:
            segs.pop()
        subs.append((closed, st, tuple(segs)))
    return tuple(subs)


def load_dxf(path: str) -> list[Shape]:
    try:
        doc = ezdxf.readfile(path)
    except ezdxf.DXFError:
        from ezdxf import recover
        doc, _ = recover.readfile(path)
    k = UNITS.get(doc.header.get("$INSUNITS", 0), 1.0)
    ctx = RenderContext(doc)
    out: list[Shape] = []

    def add(e, depth=0):
        if depth > 12:
            return
        if e.dxftype() in ("INSERT", "DIMENSION"):
            for v in e.virtual_entities():
                add(v, depth + 1)
            return
        try:
            c = ctx.resolve_all(e)
            if not c.is_visible:
                return
            rgb = colors.RGB.from_hex(c.color[:7])
            # biały w DXF oznacza "kolor domyślny" -> czarna warstwa
            layer = 0 if min(rgb) > 240 else nearest_layer(*rgb)
        except (ValueError, AttributeError):
            layer = 0
        if e.dxftype() in ("TEXT", "MTEXT"):
            _text(e, k, layer, out)
            return
        try:
            paths = [xpath.make_path(e)] if e.dxftype() != "HATCH" else list(xpath.from_hatch(e))
        except TypeError:            # element bez geometrii 2D
            return
        for p in paths:
            q = _convert(p, k)
            if q:
                out.append(Shape.path_shape(q, layer))

    for e in doc.modelspace():
        add(e)
    if not out:
        raise ValueError(tr("plik nie zawiera obsługiwanych elementów"))
    # DXF ma Y w górę: przenieś rysunek do ćwiartki dodatniej
    return out


def _text(e, k, layer, out):
    h = (e.dxf.height if e.dxftype() == "TEXT" else e.dxf.char_height) * k
    txt = e.dxf.text if e.dxftype() == "TEXT" else e.plain_text()
    if not txt.strip():
        return
    s = Shape("text", layer, p={"text": txt, "size": h, "font": "Arial", "align": "left"})
    x, y = e.dxf.insert.x * k, -e.dxf.insert.y * k
    rot = e.dxf.get("rotation", 0)
    s.m = g.mul(g.translate(x, y), g.mul(g.rotate_at(-rot), g.translate(0, -h / 2)))
    out.append(s)
