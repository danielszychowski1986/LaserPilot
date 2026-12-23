"""Ścieżki, przekształcenia i operacje na wielokątach.

Ścieżka (Path) to krotka podścieżek; podścieżka = (zamknięta, (x0, y0), segmenty),
segment = (x, y) dla linii albo (x1, y1, x2, y2, x, y) dla krzywej Béziera.
Układ dokumentu: mm, X w prawo, Y w dół, (0,0) = lewy tylny róg stołu.
"""
from __future__ import annotations

import math

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from ..i18n import tr

IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
K = 0.5522847498307936       # przybliżenie ćwiartki okręgu Bézierem


# ------------------------------------------------------------ macierze (a,b,c,d,e,f)
def mul(m, n):
    """Złożenie: najpierw n, potem m."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + c * b2, b * a2 + d * b2, a * c2 + c * d2, b * c2 + d * d2,
            a * e2 + c * f2 + e, b * e2 + d * f2 + f)


def inv(m):
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-15:
        raise ValueError(tr("macierz osobliwa"))
    return (d / det, -b / det, -c / det, a / det,
            (c * f - d * e) / det, (b * e - a * f) / det)


def apply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def apply_np(m, pts: np.ndarray) -> np.ndarray:
    return pts @ np.array([[m[0], m[1]], [m[2], m[3]]]) + np.array([m[4], m[5]])


def translate(dx, dy):
    return (1, 0, 0, 1, dx, dy)


def scale_at(sx, sy, cx=0.0, cy=0.0):
    return (sx, 0, 0, sy, cx - sx * cx, cy - sy * cy)


def rotate_at(deg, cx=0.0, cy=0.0):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return (c, s, -s, c, cx - c * cx + s * cy, cy - s * cx - c * cy)


# ------------------------------------------------------------ budowa ścieżek
def path_from_points(pts, closed=False):
    pts = [(float(x), float(y)) for x, y in pts]
    if closed and len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-9:
        pts = pts[:-1]
    return ((closed, pts[0], tuple(pts[1:])),) if len(pts) > 1 else ()


def rect_path(w, h, r=0.0):
    r = max(0.0, min(abs(r), w / 2, h / 2))
    x0, y0, x1, y1 = -w / 2, -h / 2, w / 2, h / 2
    if r <= 1e-9:
        return ((True, (x0, y0), ((x1, y0), (x1, y1), (x0, y1))),)
    k = r * (1 - K)
    return ((True, (x0 + r, y0), (
        (x1 - r, y0), (x1 - k, y0, x1, y0 + k, x1, y0 + r),
        (x1, y1 - r), (x1, y1 - k, x1 - k, y1, x1 - r, y1),
        (x0 + r, y1), (x0 + k, y1, x0, y1 - k, x0, y1 - r),
        (x0, y0 + r), (x0, y0 + k, x0 + k, y0, x0 + r, y0))),)


def ellipse_path(rx, ry):
    kx, ky = rx * K, ry * K
    return ((True, (rx, 0.0), (
        (rx, ky, kx, ry, 0.0, ry), (-kx, ry, -rx, ky, -rx, 0.0),
        (-rx, -ky, -kx, -ry, 0.0, -ry), (kx, -ry, rx, -ky, rx, 0.0))),)


def polygon_path(n, r, star=0.0):
    """Wielokąt foremny; star w (0..1) = promień wewnętrzny gwiazdy."""
    pts = []
    m = n * 2 if star > 0 else n
    for i in range(m):
        rr = r * star if star > 0 and i % 2 else r
        a = -math.pi / 2 + 2 * math.pi * i / m
        pts.append((rr * math.cos(a), rr * math.sin(a)))
    return path_from_points(pts, True)


def transform_path(path, m):
    out = []
    for closed, st, segs in path:
        ns = []
        for s in segs:
            if len(s) == 2:
                ns.append(apply(m, *s))
            else:
                ns.append(apply(m, s[0], s[1]) + apply(m, s[2], s[3]) + apply(m, s[4], s[5]))
        out.append((closed, apply(m, *st), tuple(ns)))
    return tuple(out)


def reverse_sub(sub):
    closed, st, segs = sub
    pts = [st] + [s[-2:] for s in segs]
    out = []
    for i in range(len(segs) - 1, -1, -1):
        s = segs[i]
        out.append(pts[i] if len(s) == 2 else (s[2], s[3], s[0], s[1]) + tuple(pts[i]))
    return closed, tuple(pts[-1]), tuple(out)


# ------------------------------------------------------------ spłaszczanie
def flatten_sub(sub, m=IDENT, tol=0.02) -> np.ndarray:
    """Łamana Nx2; dla zamkniętych ostatni punkt = pierwszy."""
    closed, st, segs = sub
    a, b, c, d, e, f = m
    px, py = a * st[0] + c * st[1] + e, b * st[0] + d * st[1] + f
    pts = [(px, py)]
    for s in segs:
        if len(s) == 2:
            px, py = a * s[0] + c * s[1] + e, b * s[0] + d * s[1] + f
            pts.append((px, py))
            continue
        x1, y1 = a * s[0] + c * s[1] + e, b * s[0] + d * s[1] + f
        x2, y2 = a * s[2] + c * s[3] + e, b * s[2] + d * s[3] + f
        x3, y3 = a * s[4] + c * s[5] + e, b * s[4] + d * s[5] + f
        dd = max(math.hypot(px - 2 * x1 + x2, py - 2 * y1 + y2),
                 math.hypot(x1 - 2 * x2 + x3, y1 - 2 * y2 + y3))
        n = max(1, min(500, math.ceil(math.sqrt(0.75 * dd / tol))))
        for i in range(1, n + 1):
            t = i / n
            u = 1 - t
            k0, k1, k2, k3 = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
            pts.append((k0 * px + k1 * x1 + k2 * x2 + k3 * x3,
                        k0 * py + k1 * y1 + k2 * y2 + k3 * y3))
        px, py = x3, y3
    arr = np.array(pts, dtype=float)
    if closed and math.hypot(*(arr[0] - arr[-1])) > 1e-9:
        arr = np.vstack([arr, arr[:1]])
    elif closed:
        arr[-1] = arr[0]
    if len(arr) > 1:                       # usuń powtórzone punkty
        keep = np.ones(len(arr), bool)
        keep[1:] = np.hypot(*(np.diff(arr, axis=0).T)) > 1e-7
        if closed and not keep[-1]:
            keep[-1] = True
            nz = np.nonzero(keep[:-1])[0]
            if len(nz) > 1:
                keep[nz[-1]] = False
        arr = arr[keep]
    return arr


def flatten(path, m=IDENT, tol=0.02) -> list[tuple[np.ndarray, bool]]:
    out = []
    for sub in path:
        if sub[2]:
            arr = flatten_sub(sub, m, tol)
            if len(arr) >= 2:
                out.append((arr, sub[0]))
    return out


def is_closed(p: np.ndarray, tol=1e-6) -> bool:
    return len(p) > 3 and abs(p[0, 0] - p[-1, 0]) < tol and abs(p[0, 1] - p[-1, 1]) < tol


def poly_len(p: np.ndarray) -> float:
    return float(np.hypot(*np.diff(p, axis=0).T).sum())


def bounds(polys) -> tuple[float, float, float, float] | None:
    polys = [p for p in polys if len(p)]
    if not polys:
        return None
    lo = np.min([p.min(axis=0) for p in polys], axis=0)
    hi = np.max([p.max(axis=0) for p in polys], axis=0)
    return float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1])


# ------------------------------------------------------------ wielokąty (shapely)
def rings_to_area(rings):
    """Obszar wg reguły parzystości (even-odd) z listy zamkniętych łamanych."""
    polys = []
    for r in rings:
        if len(r) >= 4:
            pg = Polygon(r)
            if not pg.is_valid:
                pg = pg.buffer(0) if pg.area else pg
            if not pg.is_empty and pg.area > 1e-9:
                polys.append(pg)
    if not polys:
        return MultiPolygon()
    if len(polys) == 1:
        return polys[0]
    tree = STRtree(polys)
    crossing = tree.query(polys, predicate="overlaps").size > 0
    simple = all(isinstance(q, Polygon) for q in polys)
    if not crossing and simple:
        inner, outer = tree.query([q.representative_point() for q in polys], predicate="within")
        depth = [0] * len(polys)
        parents: dict[int, list[int]] = {}
        for i, o in zip(inner.tolist(), outer.tolist()):
            if i != o and polys[o].area > polys[i].area:
                depth[i] += 1
                parents.setdefault(i, []).append(o)
        holes: dict[int, list] = {}
        for i, q in enumerate(polys):
            if depth[i] % 2:
                par = min(parents[i], key=lambda o: polys[o].area)
                holes.setdefault(par, []).append(q.exterior.coords)
        parts = [Polygon(q.exterior.coords, holes.get(i, [])) for i, q in enumerate(polys)
                 if depth[i] % 2 == 0]
        return unary_union([q if q.is_valid else q.buffer(0) for q in parts])
    acc = polys[0]
    for q in polys[1:]:
        acc = acc.symmetric_difference(q)
    return acc


def area_to_rings(area) -> list[np.ndarray]:
    out = []
    geoms = getattr(area, "geoms", [area])
    for g in geoms:
        if isinstance(g, Polygon) and not g.is_empty:
            g = orient(g)
            out.append(np.array(g.exterior.coords)[:, :2])
            out.extend(np.array(i.coords)[:, :2] for i in g.interiors)
        elif hasattr(g, "geoms"):
            out.extend(area_to_rings(g))
    return out


def rings_to_path(rings):
    out = []
    for r in rings:
        out.extend(path_from_points(r, True))
    return tuple(out)


def offset_rings(rings, dist, corners="round"):
    style = {"round": 1, "mitre": 2, "bevel": 3}[corners]
    return area_to_rings(rings_to_area(rings).buffer(dist, join_style=style, quad_segs=24,
                                                     mitre_limit=4))


def offset_open(p: np.ndarray, dist, corners="round"):
    style = {"round": 1, "mitre": 2, "bevel": 3}[corners]
    return area_to_rings(LineString(p).buffer(abs(dist), join_style=style, quad_segs=24))


def boolean(a_rings, b_rings, op: str):
    a, b = rings_to_area(a_rings), rings_to_area(b_rings)
    r = {"union": a.union, "subtract": a.difference, "intersect": a.intersection,
         "xor": a.symmetric_difference}[op](b)
    return area_to_rings(r)


def nesting(polys: list[np.ndarray]) -> tuple[list[int], list[list[int]]]:
    """Głębokość zagnieżdżenia i lista rodziców (zamknięte, które zawierają element)."""
    closed = [i for i, q in enumerate(polys) if is_closed(q)]
    parents: list[list[int]] = [[] for _ in polys]
    if len(closed) < 1:
        return [0] * len(polys), parents
    shp = []
    for i in closed:
        g = Polygon(polys[i])
        shp.append(g if g.is_valid else g.buffer(0))
    tree = STRtree(shp)
    pts = [Point(*((q[0] + q[1]) / 2)) for q in polys]
    a, b = tree.query(pts, predicate="within")
    areas = [g.area for g in shp]
    own = {i: k for k, i in enumerate(closed)}
    for i, k in zip(a.tolist(), b.tolist()):
        j = closed[k]
        if i == j or (i in own and areas[own[i]] >= areas[k]):
            continue
        parents[i].append(j)
    return [len(q) for q in parents], parents


# ------------------------------------------------------------ łączenie i czyszczenie
def chain(polys: list[np.ndarray], tol=0.05) -> list[np.ndarray]:
    """Łączy otwarte łamane, których końce się stykają (np. DXF z samych linii)."""
    done = [q for q in polys if is_closed(q)]
    opened = [q for q in polys if not is_closed(q)]
    if len(opened) < 2 and not any(math.dist(q[0], q[-1]) <= tol for q in opened):
        return done + opened
    grid: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def key(pt):
        return int(math.floor(pt[0] / tol)), int(math.floor(pt[1] / tol))

    for i, q in enumerate(opened):
        grid.setdefault(key(q[0]), []).append((i, 0))
        grid.setdefault(key(q[-1]), []).append((i, 1))
    used = [False] * len(opened)

    def find(pt):
        kx, ky = key(pt)
        best, bd = None, tol
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i, end in grid.get((kx + dx, ky + dy), ()):
                    if not used[i]:
                        d = math.dist(pt, opened[i][0 if end == 0 else -1])
                        if d <= bd:
                            best, bd = (i, end), d
        return best

    for i, q in enumerate(opened):
        if used[i]:
            continue
        used[i] = True
        parts = [q]
        while (nx := find(parts[-1][-1])) is not None:
            j, end = nx
            used[j] = True
            parts.append(opened[j] if end == 0 else opened[j][::-1])
        while (nx := find(parts[0][0])) is not None:
            j, end = nx
            used[j] = True
            parts.insert(0, opened[j] if end == 1 else opened[j][::-1])
        merged = np.vstack([parts[0]] + [s[1:] for s in parts[1:]])
        if len(merged) > 3 and math.dist(merged[0], merged[-1]) <= tol:
            merged[-1] = merged[0]
        done.append(merged)
    return done


def remove_overlaps(polys: list[np.ndarray], prec=0.01) -> list[np.ndarray]:
    """Usuwa odcinki powtórzone (np. wspólne krawędzie sąsiednich prostokątów)."""
    seen: set = set()
    out = []
    for q in polys:
        r = np.round(q / prec).astype(np.int64)
        cur = [q[0]]
        for i in range(len(q) - 1):
            a, b = tuple(r[i]), tuple(r[i + 1])
            k = (a, b) if a < b else (b, a)
            if k in seen:
                if len(cur) > 1:
                    out.append(np.array(cur))
                cur = [q[i + 1]]
            else:
                seen.add(k)
                cur.append(q[i + 1])
        if len(cur) > 1:
            out.append(np.array(cur))
    return out


def nearest_on(q: np.ndarray, x: float, y: float):
    """Punkt łamanej najbliższy (x, y): odległość, położenie wzdłuż łamanej, numer odcinka, punkt."""
    a, d = q[:-1], np.diff(q, axis=0)
    n2 = (d ** 2).sum(axis=1)
    t = np.clip(((x - a[:, 0]) * d[:, 0] + (y - a[:, 1]) * d[:, 1]) / np.where(n2 > 0, n2, 1), 0, 1)
    p = a + d * t[:, None]
    e = np.hypot(p[:, 0] - x, p[:, 1] - y)
    i = int(np.argmin(e))
    ln = np.sqrt(n2)
    return float(e[i]), float(ln[:i].sum() + t[i] * ln[i]), i, (float(p[i, 0]), float(p[i, 1]))


def split_by_length(p: np.ndarray, marks: list[tuple[float, float]]) -> list[np.ndarray]:
    """Wycina z łamanej fragmenty [od, do] podane długością wzdłuż ścieżki; zwraca resztę."""
    seg = np.hypot(*np.diff(p, axis=0).T)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    total = s[-1]

    def at(d):
        i = int(min(max(np.searchsorted(s, d, side="right") - 1, 0), len(seg) - 1))
        t = (d - s[i]) / seg[i] if seg[i] > 0 else 0
        return p[i] + (p[i + 1] - p[i]) * t

    def piece(a, b):
        mid = p[(s > a + 1e-9) & (s < b - 1e-9)]
        return np.vstack([[at(a)], mid, [at(b)]])

    out, pos = [], 0.0
    for a, b in sorted(marks):
        a, b = max(a, pos), min(b, total)
        if a - pos > 1e-6:
            out.append(piece(pos, a))
        pos = max(pos, b)
    if total - pos > 1e-6:
        out.append(piece(pos, total))
    return out
