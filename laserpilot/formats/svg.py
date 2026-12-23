"""Import SVG (svgelements): ścieżki, kształty, tekst jako kontur, obrazy, kolory -> warstwy."""
from __future__ import annotations

import io

import svgelements as se

from ..i18n import tr
from ..core import geometry as g
from ..core.model import Shape
from ..core.raster import to_png
from . import nearest_layer

PPI = 96.0
MM = 25.4 / PPI


def _seg_path(path: se.Path):
    subs, st, segs, cur = [], None, [], None

    def flush(closed):
        if st is not None and segs:
            s = list(segs)
            if closed and len(s[-1]) == 2 and len(s) > 1 and \
                    abs(s[-1][0] - st[0]) + abs(s[-1][1] - st[1]) < 1e-9:
                s.pop()
            subs.append((closed, st, tuple(s)))

    def pt(q):
        return float(q.x), float(q.y)

    for e in path:
        if isinstance(e, se.Move):
            flush(False)
            st, segs = pt(e.end), []
        elif isinstance(e, se.Close):
            flush(True)
            segs = []
        elif isinstance(e, se.CubicBezier):
            segs.append(pt(e.control1) + pt(e.control2) + pt(e.end))
        elif isinstance(e, se.QuadraticBezier):
            (x0, y0), (cx, cy), (x, y) = pt(e.start), pt(e.control), pt(e.end)
            segs.append((x0 + 2 / 3 * (cx - x0), y0 + 2 / 3 * (cy - y0),
                         x + 2 / 3 * (cx - x), y + 2 / 3 * (cy - y), x, y))
        elif isinstance(e, se.Arc):
            for c in e.as_cubic_curves():
                segs.append(pt(c.control1) + pt(c.control2) + pt(c.end))
        elif isinstance(e, se.Line):
            segs.append(pt(e.end))
    flush(False)
    # ścieżka domknięta geometrycznie, choć bez "Z"
    out = []
    for closed, s0, sg in subs:
        if not closed and len(sg) > 1 and abs(sg[-1][-2] - s0[0]) + abs(sg[-1][-1] - s0[1]) < 1e-6:
            closed = True
            if len(sg[-1]) == 2:
                sg = sg[:-1]
        out.append((closed, s0, sg))
    return tuple(out)


def _color(el) -> int:
    for c in (el.stroke, el.fill):
        if c is not None and c.value is not None:
            return nearest_layer(c.red, c.green, c.blue)
    return 0


def load_svg(path: str) -> list[Shape]:
    svg = se.SVG.parse(path, ppi=PPI, reify=True)
    out: list[Shape] = []
    for el in svg.elements():
        if getattr(el, "values", None) and (el.values.get("display") == "none"
                                            or el.values.get("visibility") == "hidden"):
            continue
        if isinstance(el, se.Image):
            try:
                el.load()
            except Exception:      # noqa: BLE001 - uszkodzony obraz nie blokuje reszty pliku
                continue
            if el.image is None:
                continue
            im = el.image
            m = el.transform
            w, h = im.width, im.height
            mat = (m.a * MM, m.b * MM, m.c * MM, m.d * MM, m.e * MM, m.f * MM)
            keep = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
            s = Shape.image(to_png(im.convert("RGBA" if keep else "L")), w, h)
            s.m = g.mul(mat, g.translate(w / 2, h / 2))
            out.append(s)
            continue
        if isinstance(el, se.Text):
            if el.text:
                out.append(_text(el))
            continue
        if not isinstance(el, se.Shape):
            continue
        p = _seg_path(se.Path(el))
        if p:
            out.append(Shape.path_shape(g.transform_path(p, (MM, 0, 0, MM, 0, 0)), _color(el)))
    if not out:
        raise ValueError(tr("plik nie zawiera kształtów"))
    return out


def _text(el) -> Shape:
    size = float(el.font_size or 16) * MM * 0.716         # wysokość wielkiej litery
    align = {"middle": "center", "end": "right"}.get(el.anchor, "left")
    m = el.transform
    s = Shape("text", _color(el), p={"text": el.text, "size": size, "align": align,
                                     "font": (el.font_family or "Arial").split(",")[0].strip("'\" "),
                                     "bold": str(el.values.get("font-weight", "")) in ("bold", "700")})
    x, y = float(el.x or 0) * MM, float(el.y or 0) * MM
    s.m = g.mul((m.a, m.b, m.c, m.d, m.e * MM, m.f * MM), g.translate(x, y - size / 2))
    return s
