"""Operacje edycyjne na kształtach - bez zależności od interfejsu."""
from __future__ import annotations

import math

import numpy as np

from ..i18n import tr
from . import geometry as g
from .model import MARKS, Cut, Document, Layer, Shape

LABEL_LAYER = 29


def union_bbox(shapes):
    bs = [b for s in shapes if (b := s.bbox())]
    if not bs:
        return None
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs),
            max(b[3] for b in bs))


def output_shapes(doc: Document, shapes=None):
    """Kształty, z których coś faktycznie trafi na maszynę."""
    ok = {i for i, la in doc.layers.items()
          if la.output and not la.is_tool and any(c.output for c in la.cuts)}
    return [s for s in (doc.shapes if shapes is None else shapes)
            if any(q.layer in ok for q, _ in s.leaves())]


# ------------------------------------------------------------ ścieżki
def to_paths(sh: Shape) -> list[Shape]:
    """Rozbija grupę i zamienia każdy element (poza obrazem) na zwykłą ścieżkę."""
    out = []
    for s, m in sh.leaves():
        if s.kind == "image":
            c = s.clone()
            c.m = m
        else:
            c = Shape.path_shape(g.transform_path(s.path(), m), s.layer).take_marks(s, m)
        c.power, c.order = s.power, s.order
        out.append(c)
    return out


def _share_marks(src: list[Shape], parts: list[Shape]) -> None:
    """Mostki i punkty startu trafiają do tej części, na której leżą."""
    flat = None
    for k in MARKS:
        for q in (q for s in src for q in s.p.get(k, ())):
            flat = flat or [[a for a, _ in g.flatten(n.path(), n.m, 0.05)] for n in parts]
            d = [min((g.nearest_on(a, *q)[0] for a in f if len(a) > 1), default=math.inf) for f in flat]
            n = parts[int(np.argmin(d))]
            if min(d) < 0.2:
                n.set_marks(k, (*n.p.get(k, ()), q))


def break_apart(sh: Shape) -> list[Shape]:
    out = []
    for s in to_paths(sh):
        if s.kind == "image":
            out.append(s)
            continue
        for sub in s.p["path"]:
            n = Shape.path_shape((sub,), s.layer)
            n.power, n.order = s.power, s.order
            out.append(n)
        _share_marks([s], out[-len(s.p["path"]):])
    return out


def join(shapes, tol=0.05) -> list[Shape]:
    """Łączy stykające się końce w ciągłe ścieżki, osobno dla każdej warstwy."""
    by: dict[int, list] = {}
    keep = []
    for sh in shapes:
        for s in to_paths(sh):
            if s.kind == "image":
                keep.append(s)
            else:
                by.setdefault(s.layer, []).append(s)
    out = []
    for la, ss in by.items():
        closed = tuple(sub for s in ss for sub in s.p["path"] if sub[0])
        opened = [sub for s in ss for sub in s.p["path"] if not sub[0]]
        subs = list(closed)
        if opened:
            for q in g.chain([g.flatten_sub(sub, tol=0.01) for sub in opened], tol):
                subs.extend(g.path_from_points(q, g.is_closed(q, tol)))
        new = [Shape.path_shape((sub,), la) for sub in subs]
        _share_marks(ss, new)
        out.extend(new)
    return keep + out


def rings_of(sh: Shape):
    return [a for s, m in sh.leaves() if s.kind != "image"
            for a, c in g.flatten(s.path(), m, 0.01) if c]


def boolean(shapes, op: str) -> Shape | None:
    """union | subtract | intersect | xor; pierwszy kształt jest bazą."""
    r = rings_of(shapes[0])
    for s in shapes[1:]:
        r = g.boolean(r, rings_of(s), op)
    if not r:
        return None
    return Shape.from_rings(r, next(shapes[0].leaves())[0].layer)


def offset(shapes, dist, inward=False, corners="round", layer=None, together=True) -> list[Shape]:
    out = []
    groups = [shapes] if together else [[s] for s in shapes]
    for grp in groups:
        rings = [r for s in grp for r in rings_of(s)]
        li = next(grp[0].leaves())[0].layer if layer is None else layer
        res = g.offset_rings(rings, -dist if inward else dist, corners) if rings else []
        if not inward:
            for s in grp:
                for q, m in s.leaves():
                    if q.kind != "image":
                        for a, c in g.flatten(q.path(), m, 0.01):
                            if not c:
                                res += g.offset_open(a, dist, corners)
        if res:
            out.append(Shape.from_rings(res, li))
    return out


def fillet(sh: Shape, r: float) -> list[Shape]:
    """Zaokrągla ostre narożniki między odcinkami prostymi."""
    out = []
    for s in to_paths(sh):
        if s.kind == "image":
            out.append(s)
            continue
        subs = []
        for closed, st, segs in s.p["path"]:
            segs = list(segs)
            if closed and math.dist(st, segs[-1][-2:]) > 1e-9:
                segs.append(tuple(st))
            n = len(segs)
            pts = [st] + [q[-2:] for q in segs]
            corner = {}
            for j in range(0 if closed else 1, n):
                a, b = segs[j - 1], segs[j]
                if len(a) != 2 or len(b) != 2:
                    continue
                p0 = pts[j - 1] if j else pts[n - 1]
                p, p1 = pts[j], pts[j + 1]
                u = np.subtract(p0, p)
                v = np.subtract(p1, p)
                lu, lv = np.hypot(*u), np.hypot(*v)
                if lu < 1e-9 or lv < 1e-9:
                    continue
                u, v = u / lu, v / lv
                ang = math.acos(max(-1, min(1, float(u @ v))))
                if ang > math.pi - 0.02 or ang < 0.02:
                    continue
                t = min(r / math.tan(ang / 2), lu / 2, lv / 2)
                rr = t * math.tan(ang / 2)
                k = 4 / 3 * math.tan((math.pi - ang) / 4) * rr
                A, B = np.add(p, u * t), np.add(p, v * t)
                corner[j] = (tuple(A), (*(A - u * k), *(B - v * k), *B))
            ns = []
            start = corner[0][1][-2:] if 0 in corner else st
            for j in range(n):
                nx = (j + 1) % n if closed else j + 1
                c = corner.get(nx) if (closed or nx < n) else None
                if c:
                    ns += [c[0], c[1]]
                else:
                    ns.append(segs[j])
            subs.append((closed, tuple(start), tuple(tuple(map(float, q)) for q in ns)))
        out.append(Shape.path_shape(tuple(subs), s.layer).take_marks(s))
    return out


def _signature(sh: Shape):
    out = []
    for s, m in sh.leaves():
        if s.kind == "image":
            out.append((s.layer, id(s.p["png"]), tuple(round(v, 2) for v in m)))
        else:
            out.append((s.layer, tuple(sorted(tuple(map(tuple, np.round(a, 2).tolist()))
                                              for a, _ in g.flatten(s.path(), m, 0.05)))))
    return tuple(out)


def duplicates(shapes) -> list[Shape]:
    seen, dup = set(), []
    for s in shapes:
        k = _signature(s)
        if k in seen:
            dup.append(s)
        seen.add(k)
    return dup


def open_shapes(shapes) -> list[Shape]:
    return [s for s in shapes if any(not c for q, _ in s.leaves() if q.kind != "image"
                                     for c, _, _ in q.path())]


def close_paths(sh: Shape, tol: float) -> Shape:
    """Domyka otwarte ścieżki, których końce są bliżej niż tol."""
    out = []
    for s in to_paths(sh):
        if s.kind != "image":
            s.p = {**s.p, "path": tuple(
                (True, st, segs) if not c and len(segs) > 1 and math.dist(st, segs[-1][-2:]) <= tol
                else (c, st, segs) for c, st, segs in s.p["path"])}
        out.append(s)
    return out[0] if len(out) == 1 else Shape.group(out)


# ------------------------------------------------------------ układanie
def align(shapes, how: str, bed=None) -> None:
    """left|right|top|bottom|hcenter|vcenter względem ostatnio zaznaczonego lub stołu (bed)."""
    ref = bed or shapes[-1].bbox()
    for s in shapes if bed else shapes[:-1]:
        b = s.bbox()
        if not b:
            continue
        dx = dy = 0.0
        if how == "left":
            dx = ref[0] - b[0]
        elif how == "right":
            dx = ref[2] - b[2]
        elif how == "hcenter":
            dx = (ref[0] + ref[2] - b[0] - b[2]) / 2
        elif how == "top":
            dy = ref[1] - b[1]
        elif how == "bottom":
            dy = ref[3] - b[3]
        elif how == "vcenter":
            dy = (ref[1] + ref[3] - b[1] - b[3]) / 2
        s.transform(g.translate(dx, dy))


def distribute(shapes, vertical: bool, spacing=False) -> None:
    """Równe odstępy środków albo (spacing) równe szczeliny."""
    k = 1 if vertical else 0
    it = sorted(((s, s.bbox()) for s in shapes if s.bbox()), key=lambda t: t[1][k] + t[1][k + 2])
    if len(it) < 3:
        return
    if spacing:
        size = sum(b[k + 2] - b[k] for _, b in it)
        gap = (it[-1][1][k + 2] - it[0][1][k] - size) / (len(it) - 1)
        pos = it[0][1][k]
        for s, b in it:
            d = pos - b[k]
            s.transform(g.translate(0, d) if vertical else g.translate(d, 0))
            pos += b[k + 2] - b[k] + gap
        return
    c = [(b[k] + b[k + 2]) / 2 for _, b in it]
    for i, (s, _) in enumerate(it):
        d = c[0] + (c[-1] - c[0]) * i / (len(it) - 1) - c[i]
        s.transform(g.translate(0, d) if vertical else g.translate(d, 0))


def pack(shapes, width: float, height: float, gap: float) -> int:
    """Proste układanie prostokątów na stole (półkami). Zwraca liczbę niezmieszczonych."""
    it = sorted(((s, s.bbox()) for s in shapes if s.bbox()), key=lambda t: t[1][1] - t[1][3])
    x = y = gap
    shelf = 0.0
    left = 0
    for s, b in it:
        w, h = b[2] - b[0], b[3] - b[1]
        if x + w > width and x > gap:
            x, y, shelf = gap, y + shelf + gap, 0.0
        if y + h > height or w > width:
            left += 1
            continue
        s.transform(g.translate(x - b[0], y - b[1]))
        x += w + gap
        shelf = max(shelf, h)
    return left


def _vary(sh: Shape, var: dict, n: int) -> Shape:
    """Kopia nr n z przeliczonymi polami zmiennymi."""
    from .text import expand_variables, has_variables
    c = sh.clone()
    for s, _ in c.leaves():
        if s.kind == "text" and has_variables(s.p.get("text", "")):
            s.set_param(copy=n, shown=expand_variables(s.p["text"], var, n))
    return c


def grid_array(shapes, nx, ny, dx, dy, var=None, gap=True, shift=0.0, mirror=False) -> list[Shape]:
    """Kopie (bez oryginału). gap: dx/dy to odstępy między krawędziami, inaczej skok."""
    b = union_bbox(shapes)
    px = dx + (b[2] - b[0] if gap else 0)
    py = dy + (b[3] - b[1] if gap else 0)
    out, n = [], 0
    for j in range(ny):
        for i in range(nx):
            if i or j:
                n += 1
                m = g.translate(i * px + (shift if j % 2 else 0), j * py)
                if mirror and i % 2:
                    m = g.mul(m, g.scale_at(-1, 1, (b[0] + b[2]) / 2, 0))
                for s in shapes:
                    c = _vary(s, var or {}, n)
                    c.transform(m)
                    out.append(c)
    return out


def circular_array(shapes, n, cx, cy, total=360.0, rotate=True, var=None) -> list[Shape]:
    full = abs(abs(total) - 360) < 1e-6
    step = total / (n if full else max(1, n - 1))
    b = union_bbox(shapes)
    mid = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    out = []
    for i in range(1, n):
        m = g.rotate_at(step * i, cx, cy)
        if not rotate:
            q = g.apply(m, *mid)
            m = g.translate(q[0] - mid[0], q[1] - mid[1])
        for s in shapes:
            c = _vary(s, var or {}, i)
            c.transform(m)
            out.append(c)
    return out


def copy_along(shapes, guide: Shape, n: int, rotate=True, var=None) -> list[Shape]:
    leaf, m = next(guide.leaves())
    q = max((a for a, _ in g.flatten(leaf.path(), m, 0.05)), key=g.poly_len)
    d = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(q, axis=0).T))])
    L = d[-1]
    b = union_bbox(shapes)
    c0 = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    out = []
    for i in range(n):
        t = L * i / (n if g.is_closed(q) else max(1, n - 1))
        x, y = np.interp(t, d, q[:, 0]), np.interp(t, d, q[:, 1])
        e = min(L, t + 0.05)
        s0 = max(0, e - 0.1)
        ang = math.degrees(math.atan2(np.interp(e, d, q[:, 1]) - np.interp(s0, d, q[:, 1]),
                                      np.interp(e, d, q[:, 0]) - np.interp(s0, d, q[:, 0])))
        mm = g.translate(float(x) - c0[0], float(y) - c0[1])
        if rotate:
            mm = g.mul(g.rotate_at(ang, float(x), float(y)), mm)
        for s in shapes:
            c = _vary(s, var or {}, i)
            c.transform(mm)
            out.append(c)
    return out


def refresh_text(doc: Document) -> bool:
    """Przelicza pola zmienne we wszystkich tekstach."""
    from .text import expand_variables, has_variables
    changed = False
    for sh in doc.shapes:
        for s, _ in sh.leaves():
            if s.kind == "text" and has_variables(s.p.get("text", "")):
                v = expand_variables(s.p["text"], doc.variables, int(s.p.get("copy", 0)))
                if v != s.p.get("shown"):
                    s.set_param(shown=v)
                    changed = True
    return changed


# ------------------------------------------------------------ obrazy
def mask_image(img: Shape, mask: Shape) -> Shape:
    """Wybiela obraz poza zamkniętym kształtem maski."""
    import io

    import cv2
    from PIL import Image

    from .raster import open_gray, to_png
    im = open_gray(img.p["png"])
    a = np.asarray(im).copy()
    if img.p.get("invert"):
        a = 255 - a
    h, w = a.shape
    inv = g.inv(img.m)
    polys = []
    for r in rings_of(mask):
        q = g.apply_np(inv, r)
        polys.append(np.round((q + [img.p["w"] / 2, img.p["h"] / 2])
                              * [w / img.p["w"], h / img.p["h"]] * 16).astype(np.int32))
    m = np.zeros((h, w), np.uint8)
    if polys:
        cv2.fillPoly(m, polys, 255, shift=4)
    a[m == 0] = 255
    out = img.clone()
    out.p = {**img.p, "png": to_png(Image.fromarray(a)), "invert": False}
    return out


def to_bitmap(shapes, dpi=254.0, filled=True, layer=0) -> Shape:
    import cv2
    from PIL import Image

    from .raster import to_png
    b = union_bbox(shapes)
    k = dpi / 25.4
    pad = 0.5
    x0, y0 = b[0] - pad, b[1] - pad
    w, h = b[2] - b[0] + 2 * pad, b[3] - b[1] + 2 * pad
    if w * h * k * k > 2e8:
        raise ValueError(tr("Za duży obraz - zmniejsz rozdzielczość."))
    a = np.full((math.ceil(h * k), math.ceil(w * k)), 255, np.uint8)
    for sh in shapes:
        polys = [np.round((q - [x0, y0]) * k * 16).astype(np.int32)
                 for s, m in sh.leaves() if s.kind != "image"
                 for q, _ in g.flatten(s.path(), m, 0.01)]
        if not polys:
            continue
        if filled:
            m = np.zeros_like(a)
            cv2.fillPoly(m, polys, 255, cv2.LINE_AA, 4)
            a = np.minimum(a, 255 - m)
        else:
            cv2.polylines(a, polys, False, 0, max(1, round(k * 0.1)), cv2.LINE_AA, 4)
    H, W = a.shape
    return Shape.image(to_png(Image.fromarray(a)), W / k, H / k, x0 + W / k / 2, y0 + H / k / 2,
                       layer)


# ------------------------------------------------------------ generatory
def qr_code(text: str, size: float, layer=0, level="m", quiet=False) -> Shape:
    import segno
    from shapely.geometry import box
    from shapely.ops import unary_union
    mat = [list(r) for r in segno.make(text, error=level, micro=False).matrix]
    n = len(mat)
    k = size / n
    boxes = []
    for j, row in enumerate(mat):
        i = 0
        while i < n:
            if row[i]:
                s = i
                while i < n and row[i]:
                    i += 1
                # minimalna zakładka, żeby stykające się moduły zlały się w jeden obszar
                boxes.append(box(s * k - 1e-4, j * k - 1e-4, i * k + 1e-4, (j + 1) * k + 1e-4))
            else:
                i += 1
    rings = g.area_to_rings(unary_union(boxes).simplify(5e-4))
    return Shape.from_rings([r - size / 2 for r in rings], layer)


def _label(text, x, y, size, align="center"):
    s = Shape("text", LABEL_LAYER, g.translate(x, y),
              {"text": text, "font": "Arial", "size": size, "align": align})
    return s


def material_test(speeds, powers, size=8.0, gap=2.0, mode="fill", interval=0.1, passes=1,
                  label_speed=150.0, label_power=15.0, title="", k=1.0, unit="mm/s") -> Document:
    """Siatka: wiersze = prędkość (osobne warstwy), kolumny = moc (skala mocy kształtu).

    k: ile mm/s ma jednostka prędkości (GCC podaje ją w procentach)."""
    doc = Document()
    top = max(powers)
    x0, y0 = 22.0, 16.0
    if len(speeds) > LABEL_LAYER:
        raise ValueError(tr("Najwyżej {a} prędkości.", a=LABEL_LAYER))
    for j, v in enumerate(speeds):
        doc.layers[j] = Layer(j, [Cut(mode=mode, speed=v * k, max_power=top, min_power=top,
                                      interval=interval, passes=passes)], f"{v:g} {unit}")
        doc.layer_order.append(j)
        y = y0 + j * (size + gap)
        doc.shapes.append(_label(f"{v:g}", x0 - 3, y + size / 2, min(3, size * 0.4), "right"))
        for i, pw in enumerate(powers):
            s = Shape.rect(x0 + i * (size + gap), y, size, size, 0, j)
            s.power = pw / top * 100
            doc.shapes.append(s)
    for i, pw in enumerate(powers):
        doc.shapes.append(_label(f"{pw:g}", x0 + i * (size + gap) + size / 2, y0 - 3,
                                 min(3, size * 0.35)))
    doc.shapes.append(_label(title or tr("moc % (w poziomie) / {a} (w pionie)", a=unit),
                             x0 + (len(powers) * (size + gap) - gap) / 2, y0 - 9, 2.5))
    doc.layers[LABEL_LAYER] = Layer(LABEL_LAYER, [Cut(mode="line", speed=label_speed / 3,
                                                      max_power=label_power,
                                                      min_power=label_power)], tr("Opisy"))
    doc.layer_order.insert(0, LABEL_LAYER)
    return doc


def interval_test(intervals, speed, power, w=20.0, h=10.0, gap=3.0) -> Document:
    doc = Document()
    if len(intervals) > LABEL_LAYER:
        raise ValueError(tr("Najwyżej {a} odstępów.", a=LABEL_LAYER))
    for j, v in enumerate(intervals):
        doc.layers[j] = Layer(j, [Cut(mode="fill", speed=speed, max_power=power, min_power=power,
                                      interval=v)], f"{v:.3g} mm")
        doc.layer_order.append(j)
        y = 6 + j * (h + gap)
        doc.shapes.append(Shape.rect(22, y, w, h, 0, j))
        doc.shapes.append(_label(f"{v:.3f}", 19, y + h / 2, 3, "right"))
    doc.layers[LABEL_LAYER] = Layer(LABEL_LAYER, [Cut(speed=min(50, speed), max_power=power,
                                                      min_power=power)], tr("Opisy"))
    doc.layer_order.insert(0, LABEL_LAYER)
    return doc


def similarity(p1, p2, q1, q2, scale=True):
    """Macierz podobieństwa przenosząca p1->q1, p2->q2 (print & cut)."""
    a, b = complex(*p2) - complex(*p1), complex(*q2) - complex(*q1)
    if abs(a) < 1e-6 or abs(b) < 1e-6:
        raise ValueError(tr("Punkty odniesienia są zbyt blisko siebie."))
    r = b / a
    if not scale:
        r /= abs(r)
    c = (complex(*q1) + complex(*q2)) / 2 - r * (complex(*p1) + complex(*p2)) / 2
    return r.real, r.imag, -r.imag, r.real, c.real, c.imag
