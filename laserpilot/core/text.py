"""Tekst -> ścieżki (czcionki systemowe przez Qt) oraz pola zmienne."""
from __future__ import annotations

import datetime
import math
import re

from . import geometry as g


def qpath_to_path(qp):
    from PySide6.QtGui import QPainterPath
    T = QPainterPath.ElementType
    subs, st, segs, i = [], None, [], 0

    def flush():
        if st is not None and segs:
            s = list(segs)
            closed = math.dist(st, s[-1][-2:]) < 1e-6
            if closed and len(s[-1]) == 2 and len(s) > 1:
                s.pop()
            subs.append((closed, st, tuple(s)))

    n = qp.elementCount()
    while i < n:
        e = qp.elementAt(i)
        if e.type == T.MoveToElement:
            flush()
            st, segs = (e.x, e.y), []
        elif e.type == T.LineToElement:
            segs.append((e.x, e.y))
        else:
            c2, en = qp.elementAt(i + 1), qp.elementAt(i + 2)
            segs.append((e.x, e.y, c2.x, c2.y, en.x, en.y))
            i += 2
        i += 1
    flush()
    return tuple(subs)


def text_path(p: dict):
    """p: text, font, size [mm wysokości wielkiej litery], bold, italic, spacing, line,
    align (left/center/right), upper, weld, bend (promień łuku, 0 = prosto)."""
    from PySide6.QtGui import QFont, QFontMetricsF, QPainterPath
    font = QFont(p.get("font", "Arial"))
    font.setPixelSize(200)
    font.setBold(bool(p.get("bold")))
    font.setItalic(bool(p.get("italic")))
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    fm = QFontMetricsF(font)
    k = p.get("size", 10.0) / (fm.capHeight() or 140.0)
    spacing = p.get("spacing", 0.0) / k
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        fm = QFontMetricsF(font)
    text = p.get("shown") or p.get("text", "")
    if p.get("upper"):
        text = text.upper()
    lines = text.split("\n")
    height = fm.lineSpacing() * p.get("line", 1.0)
    qp = QPainterPath()
    for i, ln in enumerate(lines):
        w = fm.horizontalAdvance(ln)
        x = {"left": 0, "center": -w / 2, "right": -w}[p.get("align", "center")]
        qp.addText(x, fm.capHeight() / 2 + (i - (len(lines) - 1) / 2) * height, font, ln)
    path = g.transform_path(qpath_to_path(qp), (k, 0, 0, k, 0, 0))
    if p.get("bend"):
        path = _bend(path, float(p["bend"]))
    if p.get("weld"):
        rings = [a for a, c in g.flatten(path, tol=0.01) if c]
        # litery nachodzące na siebie: suma osobnych obszarów, z zachowaniem otworów
        path = g.rings_to_path(g.area_to_rings(_weld(rings)))
    return path


def _weld(rings):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    if not rings:
        return Polygon()

    def signed(r):
        x, y = r[:, 0], r[:, 1]
        return float((x[:-1] * y[1:] - x[1:] * y[:-1]).sum()) / 2

    big = max(rings, key=lambda r: abs(signed(r)))
    sgn = 1 if signed(big) > 0 else -1
    solid = unary_union([Polygon(r).buffer(0) for r in rings if signed(r) * sgn > 0])
    holes = unary_union([Polygon(r).buffer(0) for r in rings if signed(r) * sgn < 0])
    return solid.difference(holes)


def _bend(path, radius: float):
    """Układa tekst na łuku; radius > 0 wygina w górę, < 0 w dół."""
    def f(x, y):
        a = x / radius
        r = radius - y
        return r * math.sin(a), radius - r * math.cos(a)
    out = []
    for closed, st, segs in path:
        ns, prev = [], st
        for s in segs:
            if len(s) == 2:                     # proste dzielimy, żeby wygięły się płynnie
                n = max(1, math.ceil(math.dist(prev, s) / 0.5))
                ns.extend(f(prev[0] + (s[0] - prev[0]) * i / n, prev[1] + (s[1] - prev[1]) * i / n)
                          for i in range(1, n + 1))
            else:
                ns.append(f(s[0], s[1]) + f(s[2], s[3]) + f(s[4], s[5]))
            prev = s[-2:]
        out.append((closed, f(*st), tuple(ns)))
    return tuple(out)


_VAR = re.compile(r"\{(\w+)(?::([^}]*))?\}")


def expand_variables(text: str, var: dict, copy: int = 0) -> str:
    """{serial:4} numer z zerami, {data:%d.%m.%Y}, {czas:%H:%M}, {csv:1} kolumna CSV."""
    now = datetime.datetime.now()

    def rep(m):
        k, a = m.group(1).lower(), m.group(2)
        if k in ("serial", "nr"):
            n = int(var.get("serial", 1)) + copy * int(var.get("serial_inc", 1))
            return str(n).zfill(int(a) if a and a.isdigit() else 1)
        if k in ("data", "date"):
            return now.strftime(a or "%d.%m.%Y")
        if k in ("czas", "time"):
            return now.strftime(a or "%H:%M")
        if k == "csv":
            rows, r = var.get("csv") or [], int(var.get("row", 0)) + copy
            col = int(a or 1) - 1
            return rows[r][col] if 0 <= r < len(rows) and 0 <= col < len(rows[r]) else ""
        return m.group(0)

    return _VAR.sub(rep, text)


def has_variables(text: str) -> bool:
    return bool(_VAR.search(text))
