"""Układanie części o dowolnym obrysie na stole albo wewnątrz wybranego kształtu.

Obrysy zamieniamy na maski punktów (powiększone o połowę odstępu i o błąd zaokrąglenia, więc odstęp nigdy nie
wychodzi mniejszy od zadanego). Korelacja maski z zajętą częścią stołu daje od razu wszystkie wolne miejsca,
a część trafia w to, które najmniej wydłuża zajęty pas od strony zera maszyny.
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass

import cv2
import numpy as np
from shapely import affinity
from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from . import geometry as g


ANGLES = {"0": (0,), "180": (0, 180), "90": (0, 90, 180, 270), "45": tuple(range(0, 360, 45)),
          "15": tuple(range(0, 360, 15))}


@dataclass
class Part:
    shapes: list                 # kształty przesuwane razem
    outline: object              # wielokąt shapely, otwory wypełnione


@dataclass
class Placed:
    part: Part
    angle: float
    dx: float                    # przesunięcie po obrocie wokół środka części [mm]
    dy: float

    def matrix(self):
        c = self.part.outline.centroid
        return g.mul(g.translate(self.dx, self.dy), g.rotate_at(self.angle, c.x, c.y))

    def outline(self):
        c = self.part.outline.centroid
        return affinity.translate(affinity.rotate(self.part.outline, self.angle, origin=(c.x, c.y)), self.dx, self.dy)


@dataclass
class Result:
    placed: list[Placed]
    left: list[Part]             # nie zmieściły się
    depth: float                 # głębokość zajętego pasa [mm]


def _solid(rings, lines):
    """Pełny obrys: suma wnętrz konturów i pogrubionych linii otwartych."""
    ps = [Polygon(r).buffer(0) for r in rings if len(r) > 3]
    ps += [LineString(q).buffer(0.05) for q in lines if len(q) > 1]
    u = unary_union([q for q in ps if not q.is_empty])
    if u.is_empty:
        return None
    ps = list(u.geoms) if isinstance(u, MultiPolygon) else [u]
    u = unary_union([Polygon(q.exterior) for q in ps])
    return u.simplify(0.02)


def parts_of(shapes) -> list[Part]:
    """Dzieli kształty na części. Otwory, napisy i linie leżące wewnątrz obrysu należą do tej samej części,
    a kontur narysowany z osobnych linii jest jedną częścią."""
    n = len(shapes)
    root = list(range(n))

    def find(i):
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i
    closed, opened, ends = [], [], {}
    for i, sh in enumerate(shapes):
        polys = [a for s, m in sh.leaves() for a, _ in g.flatten(s.path(), m, 0.05) if len(a) > 1]
        closed.append([a for a in polys if g.is_closed(a, 0.01)])
        opened.append([a for a in polys if not g.is_closed(a, 0.01)])
        for a in opened[-1]:
            for x, y in (a[0], a[-1]):
                k = round(x * 10), round(y * 10)
                for q in ((k[0] + u, k[1] + v) for u in (-1, 0, 1) for v in (-1, 0, 1)):
                    if q in ends:
                        root[find(i)] = find(ends[q])
                ends[k] = i
    by: dict[int, list[int]] = {}
    for i in range(n):
        by.setdefault(find(i), []).append(i)
    items = []
    for ids in by.values():
        rings, lines = [a for i in ids for a in closed[i]], []
        for q in g.chain([a for i in ids for a in opened[i]], 0.1):
            (rings if g.is_closed(q, 0.1) else lines).append(q)
        if (u := _solid(rings, lines)) is not None:
            items.append((ids, u))
    items.sort(key=lambda t: -t[1].area)
    outer = [u.buffer(0.1) for _, u in items]
    tree = STRtree(outer) if items else None
    top = list(range(len(items)))
    for j, (_, u) in enumerate(items):
        # tylko w wyraźnie większej: kopie leżące dokładnie na sobie to osobne części
        inside = [int(i) for i in tree.query(u, predicate="within") if i < j and u.area < items[i][1].area * 0.999]
        if inside:
            top[j] = top[min(inside)]
    out: dict[int, Part] = {}
    for j, (ids, u) in enumerate(items):
        if top[j] == j:
            out[j] = Part([shapes[i] for i in ids], u)
    for j, (ids, _) in enumerate(items):
        if top[j] != j:
            out[top[j]].shapes += [shapes[i] for i in ids]
    return list(out.values())


class _Sheet:
    """Siatka punktów stołu: 1 = zajęte."""

    def __init__(self, x0, y0, x1, y1, r, extra):
        self.x0, self.y0, self.r = x0 - extra, y0 - extra, r
        self.w = int(math.floor((x1 - x0 + 2 * extra) / r + 1e-6))
        self.h = int(math.floor((y1 - y0 + 2 * extra) / r + 1e-6))
        self.occ = np.zeros((max(1, self.h), max(1, self.w)), np.float32)

    def paint(self, poly, value, invert=False):
        m = _mask(poly, self.x0, self.y0, self.w, self.h, self.r)
        self.occ[(m == 0) if invert else (m > 0)] = value


def _mask(poly, x0, y0, w, h, r) -> np.ndarray:
    """Punkty siatki leżące w wielokącie (środki komórek)."""
    m = np.zeros((h, w), np.uint8)
    for q in getattr(poly, "geoms", [poly]):
        if q.is_empty:
            continue
        k = [np.round(((np.asarray(c.coords) - (x0, y0)) / r - 0.5) * 16).astype(np.int32)
             for c in (q.exterior, *q.interiors)]
        one = np.zeros_like(m)
        cv2.fillPoly(one, k, 1, cv2.LINE_8, 4)
        m |= one
    return m


def _flip(p, right, front):
    return affinity.scale(p, -1 if right else 1, -1 if front else 1, origin=(0, 0)) if right or front else p


class Nester:
    def __init__(self, parts: list[Part], area, gap=2.0, margin=2.0, angles=(0, 90, 180, 270), right=False,
                 front=False, obstacles=(), inside=None):
        """area: (x0, y0, x1, y1) stołu; inside: kształt, w którym układamy zamiast całego stołu."""
        self.parts, self.flip, self.gap = parts, (right, front), gap
        self.area, self.obstacles = box(*area).buffer(-margin, join_style=2), list(obstacles)
        if inside is not None:
            self.area = inside.buffer(-margin)
        side = max(area[2] - area[0], area[3] - area[1])
        many = len(parts) * len(angles)
        self.r = r = max(0.1, side / (1800 if many <= 200 else 900 if many <= 1200 else 500))
        self.extra = e = gap / 2 + 0.81 * r               # 0.81 = pół przekątnej komórki i zaokrąglenie
        if inside is not None:
            b = _flip(inside, *self.flip).bounds
            self.sheet = _Sheet(*b, r, 0.0)
            self.sheet.paint(_flip(inside, *self.flip).buffer(-max(0.0, margin - gap / 2 + 0.72 * r)), 1.0, invert=True)
        else:
            b = _flip(box(area[0] + margin, area[1] + margin, area[2] - margin, area[3] - margin), *self.flip).bounds
            self.sheet = _Sheet(*b, r, e)
        for o in obstacles:
            self.sheet.paint(_flip(o, *self.flip).buffer(e), 1.0)
        self.masks: list[list] = []                       # dla każdej części: (kąt, klucz, x0, y0)
        self.pix: dict[bytes, np.ndarray] = {}
        for p in parts:
            c, own = p.outline.centroid, {}
            for a in angles:
                q = _flip(affinity.rotate(p.outline, a, origin=(c.x, c.y)), *self.flip)
                x0, y0, x1, y1 = np.add(q.bounds, (-e, -e, e, e))
                q = q.buffer(e * 1.002)                   # łuki bufora są wielokątem, odrobinę mniejszym od koła
                w, h = (int(math.ceil((v - u) / r)) + 1 for u, v in ((x0, x1), (y0, y1)))
                m = _mask(q, x0, y0, w, h, r)
                m = m[:np.nonzero(m.any(axis=1))[0][-1] + 1, :np.nonzero(m.any(axis=0))[0][-1] + 1]
                k = repr(m.shape).encode() + np.packbits(m).tobytes()
                self.pix.setdefault(k, m.astype(np.float32))
                own.setdefault(k, (a, k, x0, y0))         # obroty dające ten sam obrys liczymy raz
            self.masks.append(list(own.values()))
        count: dict[bytes, int] = {}
        for own in self.masks:
            for _, k, _, _ in own:
                count[k] = count.get(k, 0) + 1
        self.keep = {k for k, c in sorted(count.items(), key=lambda t: -t[1])[:80] if c > 1}

    def _busy(self, occ, m) -> np.ndarray | None:
        if m.shape[0] > occ.shape[0] or m.shape[1] > occ.shape[1]:
            return None
        return cv2.matchTemplate(occ, m, cv2.TM_CCORR) > 0.5

    def run(self, order, stop=lambda: False) -> tuple[list, list[int], int] | None:
        """Układa części w podanej kolejności. Zwraca (położenia, niezmieszczone, zajęty pas w punktach)."""
        occ, used = self.sheet.occ.copy(), 0
        maps: dict[bytes, np.ndarray | None] = {}
        done, left, bad = [], [], set()
        H = occ.shape[0]
        for i in order:
            if stop():
                return None
            best = None
            for a, k, x0, y0 in self.masks[i]:
                if k in bad:
                    continue
                m = self.pix[k]
                h = m.shape[0]
                if k in self.keep:
                    if k not in maps:
                        maps[k] = self._busy(occ, m)
                    busy = maps[k]
                else:                                     # dalej niż zajęty pas i tak jest pusto
                    busy = self._busy(occ[:min(H, max(used, self._first) + 2 * h)], m)
                    if busy is not None and busy.all() and occ.shape[0] > busy.shape[0] + h - 1:
                        busy = self._busy(occ, m)
                if busy is None:
                    bad.add(k)
                    continue
                rows = np.nonzero(~busy.all(axis=1))[0]
                if not len(rows):
                    bad.add(k)
                    continue
                y = int(rows[0])
                x = int(np.argmin(busy[y]))
                cost = max(used, y + h), y + h, x + m.shape[1]
                if best is None or cost < best[0]:
                    best = cost, a, k, x, y, x0, y0
            if best is None:
                left.append(i)
                continue
            cost, a, k, x, y, x0, y0 = best
            m = self.pix[k]
            h, w = m.shape
            occ[y:y + h, x:x + w] = np.maximum(occ[y:y + h, x:x + w], m)
            used = cost[0]
            done.append((i, a, x, y, x0, y0))
            for n, busy in maps.items():
                if busy is not None:
                    self._update(busy, m, self.pix[n], x, y)
        return done, left, used

    _first = 0

    @staticmethod
    def _update(busy, m, n, x, y) -> None:
        """Dopisuje do mapy zajętości maski n miejsca zablokowane przez właśnie położoną część m."""
        h, w = n.shape
        pad = cv2.copyMakeBorder(m, h - 1, h - 1, w - 1, w - 1, cv2.BORDER_CONSTANT, value=0)
        hit = cv2.matchTemplate(pad, n, cv2.TM_CCORR) > 0.5
        y0, x0 = y - h + 1, x - w + 1
        a, b = max(0, y0), max(0, x0)
        c, d = min(busy.shape[0], y0 + hit.shape[0]), min(busy.shape[1], x0 + hit.shape[1])
        if a < c and b < d:
            busy[a:c, b:d] |= hit[a - y0:c - y0, b - x0:d - x0]

    def solve(self, seconds=10.0, seed=1) -> Result:
        """Pierwszy układ od największych części, potem do końca czasu próby z inną kolejnością."""
        free = np.nonzero((self.sheet.occ < 0.5).any(axis=1))[0]
        self._first = int(free[0]) if len(free) else 0
        end = time.monotonic() + seconds
        area = [p.outline.area for p in self.parts]
        size = [max(p.outline.bounds[2] - p.outline.bounds[0], p.outline.bounds[3] - p.outline.bounds[1])
                for p in self.parts]
        idx = list(range(len(self.parts)))
        orders = [sorted(idx, key=lambda i: -area[i]), sorted(idx, key=lambda i: -size[i]),
                  sorted(idx, key=lambda i: -area[i] * size[i])]
        best = score = order = None
        rnd = random.Random(seed)
        n = 0
        while best is None or time.monotonic() < end:
            o = orders[n] if n < len(orders) else self._shuffle(order, rnd)
            n += 1
            got = self.run(o, (lambda: False) if best is None else (lambda: time.monotonic() > end))
            if got is None:
                break
            sc = (round(sum(area[i] for i in got[1]), 3), got[2], sum(y for _, _, _, y, _, _ in got[0]))
            if score is None or sc < score:
                best, score, order = got, sc, o
            if len(idx) < 2:
                break
        s, (right, front) = self.sheet, self.flip
        out = []
        for i, a, x, y, x0, y0 in best[0]:
            dx, dy = s.x0 + x * s.r - x0, s.y0 + y * s.r - y0
            out.append(Placed(self.parts[i], a, -dx if right else dx, -dy if front else dy))
        self._tighten(out, max(end, time.monotonic() + 3))
        return Result(out, [self.parts[i] for i in best[1]], self._depth(out))

    def _depth(self, placed) -> float:
        if not placed:
            return 0.0
        ys = [v for p in placed for v in p.outline().bounds[1::2]]
        a = self.area.bounds
        return max(0.0, a[3] - min(ys) if self.flip[1] else max(ys) - a[1])

    def _tighten(self, placed, end) -> None:
        """Maski mają zapas na zaokrąglenie, więc na koniec dosuwamy części już na dokładnych obrysach."""
        if len(placed) > 600:
            return
        sx, sy = (1 if f else -1 for f in self.flip)
        now = [p.outline() for p in placed]
        fix = [o.bounds for o in self.obstacles]
        bb = np.array([q.bounds for q in now] + fix, float).reshape(-1, 4)
        geo = now + list(self.obstacles)
        area = self.area.buffer(1e-6)

        def ok(i, q):
            b = np.add(q.bounds, (-self.gap, -self.gap, self.gap, self.gap))
            near = np.nonzero((bb[:, 0] < b[2]) & (bb[:, 2] > b[0]) & (bb[:, 1] < b[3]) & (bb[:, 3] > b[1]))[0]
            return area.covers(q) and all(geo[j].distance(q) >= self.gap - 1e-6 for j in near if j != i)
        by = sorted(range(len(now)), key=lambda i: (-sy * now[i].centroid.y, -sx * now[i].centroid.x))
        for _ in range(2):
            for i in by:
                for ux, uy in ((0, sy), (sx, 0)):
                    if time.monotonic() > end:
                        return
                    lo, hi = 0.0, 8 * self.r
                    while hi - lo > 0.02:
                        d = (lo + hi) / 2
                        if ok(i, affinity.translate(geo[i], ux * d, uy * d)):
                            lo = d
                        else:
                            hi = d
                    if lo:
                        geo[i] = affinity.translate(geo[i], ux * lo, uy * lo)
                        bb[i] = geo[i].bounds
                        placed[i].dx += ux * lo
                        placed[i].dy += uy * lo

    @staticmethod
    def _shuffle(order, rnd):
        o = list(order)
        for _ in range(max(1, len(o) // 8)):
            i = rnd.randrange(len(o))
            j = min(len(o) - 1, max(0, i + rnd.randint(-6, 6)))
            o[i], o[j] = o[j], o[i]
        return o


def set_aside(parts: list[Part], area, front=False, gap=10.0) -> None:
    """Odkłada niezmieszczone części w rzędach obok stołu, żeby nie leżały na ułożonych."""
    x, y, row = area[0], (area[1] - gap if front else area[3] + gap), 0.0
    for p in parts:
        b = p.outline.bounds
        w, h = b[2] - b[0], b[3] - b[1]
        if x > area[0] and x + w > area[2]:
            x, y, row = area[0], y + (-1 if front else 1) * (row + gap), 0.0
        m = g.translate(x - b[0], (y - b[3]) if front else (y - b[1]))
        for s in p.shapes:
            s.transform(m)
        x, row = x + w + gap, max(row, h)
