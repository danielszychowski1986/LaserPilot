"""Import projektów LightBurn (.lbrn i .lbrn2)."""
from __future__ import annotations

import base64
import re
import xml.etree.ElementTree as ET

from ..i18n import tr
from ..core import geometry as g
from ..core.model import TOOL_BASE, Layer, Shape
from .lightburn import project_layers

NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def _v_attrs(s: str) -> dict:
    return {k: float(v) for k, v in re.findall(rf"(c[01][xy])({NUM})", s)}


def _path(el, shared: dict):
    verts, prims = [], []
    vl, pl = el.find("VertList"), el.find("PrimList")
    vid, pid = el.get("VertID"), el.get("PrimID")
    if vl is not None and vl.text:
        for m in re.finditer(rf"V({NUM}) ({NUM})((?:c[01][xy]{NUM})*)", vl.text):
            verts.append((float(m[1]), float(m[2]), _v_attrs(m[3])))
        if vid:
            shared["v" + vid] = verts
    elif vid and "v" + vid in shared:
        verts = shared["v" + vid]
    else:
        for v in el.findall("V"):
            a = {k: float(v.get(k)) for k in ("c0x", "c0y", "c1x", "c1y") if v.get(k) is not None}
            verts.append((float(v.get("vx")), float(v.get("vy")), a))
    if pl is not None and pl.text:
        if pl.text.strip() == "LineClosed":
            prims = [("L", i, (i + 1) % len(verts)) for i in range(len(verts))]
        else:
            prims = [(m[1], int(m[2]), int(m[3])) for m in
                     re.finditer(r"([LB])(\d+) (\d+)", pl.text)]
        if pid:
            shared["p" + pid] = prims
    elif pid and "p" + pid in shared:
        prims = shared["p" + pid]
    else:
        prims = [(p.get("T"), int(p.get("p0")), int(p.get("p1"))) for p in el.findall("P")]
    if not verts:
        return ()
    if not prims:                                   # sama lista wierzchołków = łamana
        prims = [("L", i, i + 1) for i in range(len(verts) - 1)]
    subs, st, segs, last, first = [], None, [], None, None

    def flush():
        if segs:
            closed = last == first
            s = list(segs)
            if closed and len(s[-1]) == 2 and len(s) > 1:
                s.pop()
            subs.append((closed, st, tuple(s)))

    for t, a, b in prims:
        va, vb = verts[a], verts[b]
        if a != last:
            flush()
            st, segs, first = va[:2], [], a
        if t == "B":
            c0, c1 = va[2], vb[2]
            segs.append((c0.get("c0x", va[0]), c0.get("c0y", va[1]),
                         c1.get("c1x", vb[0]), c1.get("c1y", vb[1]), vb[0], vb[1]))
        else:
            segs.append(vb[:2])
        last = b
        if b == first:
            flush()
            segs, last, first = [], None, None
    flush()
    return tuple(subs)


def _xform(el):
    x = el.find("XForm")
    v = [float(t) for t in x.text.split()] if x is not None and x.text else []
    return tuple(v) if len(v) == 6 else g.IDENT


def _shape(el, shared) -> Shape | None:
    t = el.get("Type")
    layer = int(el.get("CutIndex", 0))
    m = _xform(el)
    sh = None
    if t == "Rect":
        sh = Shape("rect", layer, m, {"w": float(el.get("W")), "h": float(el.get("H")),
                                      "r": max(0.0, float(el.get("Cr", 0)))})
    elif t == "Ellipse":
        sh = Shape("ellipse", layer, m, {"rx": float(el.get("Rx")), "ry": float(el.get("Ry"))})
    elif t in ("Path", "Polygon"):
        p = _path(el, shared)
        if not p and t == "Polygon":
            # w LightBurn wielokąt ma półosie Rx, Ry i N boków
            n = int(el.get("N", 6))
            m = g.mul(m, (float(el.get("Rx", 1)), 0, 0, float(el.get("Ry", 1)), 0, 0))
            p = g.polygon_path(n, 1.0)
        if p:
            sh = Shape.path_shape(p, layer, m)
    elif t == "Group":
        ch = el.find("Children")
        kids = [s for c in (ch if ch is not None else []) if (s := _shape(c, shared))]
        if kids:
            sh = Shape("group", kids[0].layer, m, children=kids)
    elif t == "Text":
        b = el.find("BackupPath")
        if b is not None:
            s = _shape(b, shared)
            if s:
                s.set_layer(layer)
                return s
        sh = Shape("text", layer, g.mul(m, (1, 0, 0, -1, 0, 0)), {
            "text": el.get("Str", ""), "size": float(el.get("H", 10)), "align": {
                "0": "left", "1": "center", "2": "right"}.get(el.get("Ah", "1"), "center"),
            "font": el.get("Font", "Arial").split(",")[0]})
    elif t == "Bitmap":
        data = el.get("Data")
        if data:
            sh = Shape.image(base64.b64decode(data), float(el.get("W")), float(el.get("H")),
                             layer=layer)
            sh.m = g.mul(m, (1, 0, 0, -1, 0, 0))
            sh.p.update(gamma=float(el.get("Gamma", 1)), contrast=float(el.get("Contrast", 0)),
                        brightness=float(el.get("Brightness", 0)))
    if sh is not None:
        sh.power = float(el.get("PowerScale", 100))
        sh.order = int(float(el.get("CutOrderPriority", 0)))
        sh.locked = el.get("Locked") == "1"
    return sh


def _layers(root, shapes) -> dict[int, Layer]:
    """LightBurn trzyma w jednym kolorze osobno ustawienia linii i obrazu, my mamy jedną warstwę."""
    vec, img = {}, {}
    for q in project_layers(root):
        q.layer.lost = q.lost                       # czego nie przeniesiono; nie trafia do pliku projektu
        (img if q.image else vec)[q.layer.index] = q.layer
    leaves = [q for s in shapes for q, _ in s.leaves()]
    pics = {q.layer for q in leaves if q.kind == "image"}
    lines = {q.layer for q in leaves if q.kind != "image"}
    out = dict(vec)
    for i, la in img.items():
        if i not in vec or (i in pics and i not in lines):
            out[i] = la
        elif i in pics:
            free = next((k for k in range(TOOL_BASE) if k not in vec and k not in img and k not in out), None)
            if free is None:
                continue
            la.index = free
            out[free] = la
            for q in leaves:
                if q.kind == "image" and q.layer == i:
                    q.layer = free
    return out


def load_lbrn(path: str, dev) -> tuple[list[Shape], dict[int, Layer]]:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        raise ValueError(tr("uszkodzony plik ({e})", e=e)) from e
    if root.tag != "LightBurnProject":
        raise ValueError(tr("to nie jest projekt LightBurn"))
    shared: dict = {}
    shapes = [s for el in root.findall("Shape") if (s := _shape(el, shared))]
    if not shapes:
        raise ValueError(tr("projekt nie zawiera kształtów"))
    layers = _layers(root, shapes)
    # Zapis LightBurna: Mirror = położenie zera. Bez lustra: X w prawo, Y w górę od przodu.
    mx = root.get("MirrorX", "False").lower() == "true"
    my = root.get("MirrorY", "False").lower() == "true"
    conv = (-1 if mx else 1, 0, 0, 1 if my else -1, dev.width if mx else 0, 0 if my else dev.height)
    for s in shapes:
        s.transform(conv)
    return shapes, layers
