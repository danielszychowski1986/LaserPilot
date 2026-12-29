"""CAM: dokument -> plan pracy (operacje dla sterownika, wspólne dla podglądu i pliku RD)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from ..i18n import tr
from . import geometry as g
from . import raster
from .job import z_depth
from .model import Cut, Document, Layer, color_rgb


@dataclass
class Row:
    """Linia skanowania: c - współrzędna stała, e - granice odcinków w kierunku ruchu,
    on - moc każdego odcinka w % (0 = wyłączony)."""
    c: float
    e: np.ndarray
    on: np.ndarray


@dataclass
class Op:
    kind: str                       # vector | hscan | vscan
    cut: Cut
    layer: int
    color: tuple[int, int, int]
    name: str = ""
    polys: list[np.ndarray] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    gray: bool = False
    power_scale: float = 1.0
    passes: int = 1
    first_pass: int = 0             # które to przejście warstwy (gdy każde jest osobną operacją)

    def bbox(self):
        if self.kind == "vector":
            return g.bounds(self.polys)
        if not self.rows:
            return None
        lo = min(float(r.e.min()) for r in self.rows)
        hi = max(float(r.e.max()) for r in self.rows)
        c0, c1 = min(r.c for r in self.rows), max(r.c for r in self.rows)
        return (lo, c0, hi, c1) if self.kind == "hscan" else (c0, lo, c1, hi)


@dataclass
class Plan:
    ops: list[Op]
    warnings: list[str] = field(default_factory=list)

    def bbox(self):
        bs = [b for o in self.ops if (b := o.bbox())]
        if not bs:
            return None
        return (min(b[0] for b in bs), min(b[1] for b in bs),
                max(b[2] for b in bs), max(b[3] for b in bs))

    def map_points(self, fn) -> "Plan":
        """Przekształca plan (np. print&cut); dozwolone dla dowolnego podobieństwa,
        skany są wtedy zamieniane na wektory."""
        ops = []
        for o in self.ops:
            polys = o.polys if o.kind == "vector" else rows_to_polys(o)
            n = Op("vector", o.cut, o.layer, o.color, o.name, [fn(q) for q in polys], [],
                   False, o.power_scale, o.passes, o.first_pass)
            ops.append(n)
        return Plan(ops, list(self.warnings))


def rows_to_polys(op: Op) -> list[np.ndarray]:
    out = []
    for r in op.rows:
        for i in np.nonzero(r.on > 0)[0]:
            a, b = r.e[i], r.e[i + 1]
            out.append(np.array([[a, r.c], [b, r.c]] if op.kind == "hscan"
                                else [[r.c, a], [r.c, b]]))
    return out


# ------------------------------------------------------------ wypełnianie liniami
def scanlines(rings: list[np.ndarray], interval: float):
    """Przecięcia poziomych linii z wielokątami (even-odd).

    Zwraca (y[k], k_idx, xa, xb): odcinki [xa, xb] w liniach k, posortowane."""
    if not rings:
        return None
    a = np.vstack([r[:-1] for r in rings])
    b = np.vstack([r[1:] for r in rings])
    ymin, ymax = float(a[:, 1].min()), float(a[:, 1].max())
    n = int(math.floor((ymax - ymin) / interval + 1e-9))
    if n < 1:
        n = 1
    if n > 200_000:
        raise ValueError(tr("Zbyt mały interwał linii dla tego rozmiaru."))
    y0 = (ymin + ymax) / 2 - (n - 1) * interval / 2
    swap = a[:, 1] > b[:, 1]
    lo = np.where(swap[:, None], b, a)
    hi = np.where(swap[:, None], a, b)
    ka = np.ceil((lo[:, 1] - y0) / interval - 1e-12).astype(np.int64)
    kb = np.ceil((hi[:, 1] - y0) / interval - 1e-12).astype(np.int64)   # [lo, hi)
    ka, kb = np.clip(ka, 0, n), np.clip(kb, 0, n)
    cnt = np.maximum(kb - ka, 0)
    idx = np.repeat(np.arange(len(a)), cnt)
    if not len(idx):
        return None
    off = np.arange(len(idx)) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    k = ka[idx] + off
    y = y0 + k * interval
    dy = hi[idx, 1] - lo[idx, 1]
    x = lo[idx, 0] + (hi[idx, 0] - lo[idx, 0]) * (y - lo[idx, 1]) / dy
    o = np.lexsort((x, k))
    k, x = k[o], x[o]
    m = len(k) // 2 * 2
    ks, xa, xb = k[0:m:2], x[0:m:2], x[1:m:2]
    good = (xb - xa > 1e-4) & (ks == k[1:m:2])
    return y0 + np.arange(n) * interval, ks[good], xa[good], xb[good]


def _rows_from_spans(ys, ks, xa, xb, power, bidir, join=0.0) -> list[Row]:
    rows = []
    fwd = True
    starts = np.nonzero(np.concatenate([[True], np.diff(ks) > 0]))[0] if len(ks) else []
    ends = np.append(starts[1:], len(ks)) if len(ks) else []
    for s, t in zip(starts, ends):
        e = np.empty(2 * (t - s))
        e[0::2], e[1::2] = xa[s:t], xb[s:t]
        on = np.zeros(len(e) - 1)
        on[0::2] = power
        if not fwd:
            e, on = e[::-1].copy(), on[::-1].copy()
        rows.append(Row(float(ys[ks[s]]), e, on))
        if bidir:
            fwd = not fwd
    return rows


def fill_rows(rings, cut: Cut, vertical: bool) -> list[Row]:
    if vertical:
        rings = [r[:, ::-1] for r in rings]
    sc = scanlines(rings, cut.interval)
    return _rows_from_spans(*sc, 100.0, cut.bidir) if sc else []


RAMP_STEPS = 16


def ramp_rows(rings, cut: Cut, vertical: bool, scale: float = 1.0) -> list[Row] | None:
    """Wypełnienie ze stożkiem: przy wzorze moc minimalna, dalej rośnie do maksymalnej, więc litery
    pieczątki dostają pochyłe ścianki. None, gdy nie ma krawędzi, od której stożek mógłby się zacząć."""
    depth = g.nesting(rings)[0]
    walls = [r for r, d in zip(rings, depth) if d or cut.ramp_outer]
    if not walls:
        return None
    rows = fill_rows(rings, cut, vertical)
    x0, y0, x1, y1 = g.bounds(rings)
    px = max(0.01, min(0.1, cut.ramp / RAMP_STEPS), math.sqrt((x1 - x0) * (y1 - y0) / 40e6))
    img = np.full((math.ceil((y1 - y0) / px) + 3, math.ceil((x1 - x0) / px) + 3), 255, np.uint8)
    org = np.array([x0 - px, y0 - px])               # środek piksela (0, 0)
    cv2.polylines(img, [np.round((r - org) / px * 16).astype(np.int32) for r in walls], True, 0, 1, cv2.LINE_8, 4)
    far = cv2.distanceTransform(img, cv2.DIST_L2, cv2.DIST_MASK_PRECISE) * px
    lo, hi = sorted((cut.min_power, cut.max_power))
    step = max(px, cut.ramp / RAMP_STEPS)
    for r in rows:
        d = np.diff(r.e)
        k = np.where(r.on > 0, np.maximum(1, np.ceil(np.abs(d) / step)), 1).astype(np.int64)
        i = np.repeat(np.arange(len(d)), k)
        f = (np.arange(len(i)) - np.repeat(np.cumsum(k) - k, k)) / k[i]
        a = r.e[i] + d[i] * f
        mid, c = a + d[i] / k[i] / 2, np.full(len(i), r.c)
        q = np.column_stack((c, mid) if vertical else (mid, c))
        q = np.round((q - org) / px).astype(np.int64)
        t = far[np.clip(q[:, 1], 0, img.shape[0] - 1), np.clip(q[:, 0], 0, img.shape[1] - 1)] / cut.ramp
        t = np.round(np.minimum(t, 1) * RAMP_STEPS) / RAMP_STEPS
        v = np.where(r.on[i] > 0, np.clip((lo + (hi - lo) * t) * scale, 0.1, 100), 0)
        keep = np.concatenate([[True], np.diff(v) != 0])
        r.e, r.on = np.append(a[keep], r.e[-1]), v[keep]
    return rows


def fill_vectors(rings, cut: Cut, angle: float) -> list[np.ndarray]:
    """Wypełnienie pod dowolnym kątem - zwykłe odcinki."""
    m = g.rotate_at(-angle)
    back = g.rotate_at(angle)
    sc = scanlines([g.apply_np(m, r) for r in rings], cut.interval)
    if not sc:
        return []
    ys, ks, xa, xb = sc
    out, fwd, last = [], True, -1
    row: list = []

    def flush():
        nonlocal fwd
        out.extend(row if fwd else [q[::-1] for q in reversed(row)])
        if cut.bidir:
            fwd = not fwd
        row.clear()
    for k, a, b in zip(ks.tolist(), xa.tolist(), xb.tolist()):
        if k != last and row:
            flush()
        last = k
        row.append(g.apply_np(back, np.array([[a, ys[k]], [b, ys[k]]])))
    if row:
        flush()
    return out


def offset_fill(rings, interval: float) -> list[np.ndarray]:
    area = g.rings_to_area(rings)
    out, d = [], interval / 2
    levels = []
    while len(levels) < 20000:
        r = g.area_to_rings(area.buffer(-d, join_style=2, mitre_limit=3))
        if not r:
            break
        levels.append(r)
        d += interval
    for lv in levels:
        out.extend(lv)
    return out


# ------------------------------------------------------------ obrazy
def image_rows(sh, m, cut: Cut, vertical: bool, scale: float) -> tuple[list[Row], bool]:
    step = max(0.02, cut.interval)
    a, x0, y0 = raster.sample(sh.p, m, step, vertical, cut.negative)
    s0, c0 = (y0, x0) if vertical else (x0, y0)
    gray = cut.dither == "gray"
    if gray:
        lo, hi = cut.min_power, cut.max_power
        depth = (255 - a.astype(np.float32)) / 255
        depth = np.round(depth * 64) / 64
        v = np.where(depth > 0.01, np.maximum(0.1, (lo + (hi - lo) * depth) * scale), 0)
        v = np.minimum(v, 100).astype(np.float32)
    else:
        v = np.where(raster.dither(a, cut.dither, step, cut.halftone_lpi, cut.halftone_angle),
                     100.0, 0.0).astype(np.float32)
    rows, fwd = [], True
    for i in range(v.shape[0]):
        r = v[i]
        nz = np.nonzero(r)[0]
        if not len(nz):
            continue
        first, last = nz[0], nz[-1] + 1
        r = r[first:last]
        ch = np.nonzero(np.diff(r))[0] + 1
        e = np.concatenate([[0], ch, [len(r)]]) + first
        on = r[np.concatenate([[0], ch]).astype(int)].astype(float)
        e = s0 + e * step
        if not fwd:
            e, on = e[::-1].copy(), on[::-1].copy()
        rows.append(Row(c0 + (i + 0.5) * step, e, on))
        if cut.bidir:
            fwd = not fwd
    return rows, gray


# ------------------------------------------------------------ linie
def _marks(kind: str, grp, flat) -> list[tuple]:
    """Ręczne mostki albo punkty startu na konturach dokumentu: (x, y, prostokąt konturu)."""
    out, by = [], {}
    if any(s.p.get(kind) for s, _ in grp):
        for a, _, k in flat:
            if len(a) > 1:
                by.setdefault(k, []).append(a)
    for k, (s, m) in enumerate(grp):
        own = by.get(k)
        for q in s.p.get(kind, ()) if own else ():
            x, y = g.apply(m, *q)
            _, _, _, pt, a = min(((*g.nearest_on(a, x, y), a) for a in own), key=lambda t: t[0])
            out.append((*pt, g.bounds([a])))
    return out


def _assign(marks, polys, tol: float) -> dict[int, list]:
    """Przydziela punkty do konturów, które zostały po kompensacji szczeliny i łączeniu linii."""
    out: dict[int, list] = {}
    if not marks or not polys:
        return out
    bb = np.array([g.bounds([q]) for q in polys])
    for x, y, box in marks:
        near = np.nonzero((bb[:, 0] <= x + tol) & (bb[:, 1] <= y + tol) & (bb[:, 2] >= x - tol) & (bb[:, 3] >= y - tol))[0]
        best = None
        for i in near:
            if len(polys[i]) > 1:
                d = g.nearest_on(polys[i], x, y)[0]
                # wspólna krawędź dwóch kształtów: wygrywa ten, który ma taki sam rozmiar
                score = d + 0.001 * float(np.abs(bb[i] - box).sum())
                if d <= tol and (best is None or score < best[0]):
                    best = score, int(i)
        if best:
            out.setdefault(best[1], []).append((x, y))
    return out


def _start_at(q: np.ndarray, x: float, y: float) -> np.ndarray:
    """Zaczyna kontur w wybranym punkcie; otwartą linię od bliższego końca."""
    _, s, i, pt = g.nearest_on(q, x, y)
    if not g.is_closed(q):
        return q[::-1] if s > g.poly_len(q) / 2 else q
    p = np.array([pt])
    r = np.vstack([p, q[i + 1:-1], q[:i + 1], p])
    keep = np.concatenate([[True], np.hypot(*np.diff(r, axis=0).T) > 1e-9])
    return r[keep]


def _gaps(q: np.ndarray, centers, size: float, before: float, after: float) -> list[tuple[float, float]]:
    """Przerwy na mostki, także gdy przechodzą przez początek konturu albo wypadają na zakładce."""
    L = g.poly_len(q)
    if not g.is_closed(q):
        return [(c - size / 2, c + size / 2) for c in centers]
    return [(max(before, before + c - size / 2 + n * L), min(before + L + after, before + c + size / 2 + n * L))
            for c in centers for n in (-1, 0, 1)
            if before + c + size / 2 + n * L > before and c - size / 2 + n * L < L + after]


def _tab_count(q: np.ndarray, cut) -> int:
    return max(1, round(g.poly_len(q) / cut.tab_spacing)) if cut.tab_spacing > 0 else cut.tabs


def _perforate(q: np.ndarray, on: float, off: float) -> list[np.ndarray]:
    L = g.poly_len(q)
    if on <= 0 or off <= 0 or L / (on + off) > 200_000:
        return [q]
    return g.split_by_length(q, [(d + on, d + on + off) for d in np.arange(0, L, on + off)])


def _leads(q: np.ndarray, inside_is_part: bool, lin: float, lout: float) -> np.ndarray:
    """Najazd/wyjazd pod kątem 45° po stronie odpadu."""
    x, y = q[:, 0], q[:, 1]
    ccw = float((x[:-1] * y[1:] - x[1:] * y[:-1]).sum()) > 0
    # normalna wskazująca na zewnątrz konturu
    sgn = 1.0 if ccw == inside_is_part else -1.0

    def direction(a, b):
        d = b - a
        return d / (np.hypot(*d) or 1)
    parts = [q]
    if lin > 0:
        t = direction(q[0], q[1])
        nrm = np.array([t[1], -t[0]]) * sgn
        parts.insert(0, (q[0] + (nrm - t) * lin / math.sqrt(2))[None])
    if lout > 0:
        t = direction(q[-2], q[-1])
        nrm = np.array([t[1], -t[0]]) * sgn
        parts.append((q[-1] + (nrm + t) * lout / math.sqrt(2))[None])
    return np.vstack(parts)


def _start_mid_edge(q: np.ndarray) -> np.ndarray:
    """Przenosi początek konturu na środek najdłuższego boku - w narożniku najazd
    pod kątem 45° mógłby wejść w materiał, który zostaje."""
    L = np.hypot(*np.diff(q, axis=0).T)
    i = int(np.argmax(L))
    mid = ((q[i] + q[i + 1]) / 2)[None]
    return np.vstack([mid, q[i + 1:-1], q[:i + 1], mid])


def order_polys(polys: list[np.ndarray], opt: dict, start=(0.0, 0.0), prio=None, fixed=()):
    """Kolejność: priorytet, najpierw wewnętrzne, potem najbliższy sąsiad.

    fixed: numery konturów z wybranym początkiem, tych nie wolno zaczynać gdzie indziej."""
    n = len(polys)
    if n < 2 and not opt.get("best_start"):
        return polys
    inner = opt.get("inner_first", True) and n <= 20000
    parents = g.nesting(polys)[1] if inner else [[] for _ in polys]
    waiting = [0] * n                      # ile elementów wewnątrz czeka na wycięcie
    for ps in parents:
        for j in ps:
            waiting[j] += 1
    prio = np.zeros(n) if prio is None else np.asarray(prio, float)
    closed = np.array([g.is_closed(q) for q in polys])
    if not opt.get("reduce_travel", True):
        depth = [len(q) for q in parents]
        idx = sorted(range(n), key=lambda i: (-prio[i], -depth[i]))
        return [polys[i] for i in idx]
    # punkty kandydujące: dla zamkniętych wszystkie wierzchołki, dla otwartych końce
    best_start = opt.get("best_start", True)
    pts, own, vert = [], [], []
    many = sum(len(q) for q in polys) * n > 4e8
    for i, q in enumerate(polys):
        if i in fixed:
            k = np.array([0])
        elif closed[i] and best_start and not many:
            k = np.arange(len(q) - 1)
        elif closed[i]:
            k = np.array([0])
        else:
            k = np.array([0, len(q) - 1])
        pts.append(q[k])
        own.append(np.full(len(k), i))
        vert.append(k)
    pts, own, vert = np.vstack(pts), np.concatenate(own), np.concatenate(vert)
    wait = np.array(waiting)
    done = np.zeros(n, bool)
    pos = np.array(start, float)
    out = []
    for step in range(n):
        ready = ~done & (wait == 0)
        if not ready.any():
            ready = ~done
        top = prio[ready].max()
        ready &= prio == top
        ok = ready[own]
        d2 = np.where(ok, (pts[:, 0] - pos[0]) ** 2 + (pts[:, 1] - pos[1]) ** 2, np.inf)
        j = int(np.argmin(d2))
        i, k = int(own[j]), int(vert[j])
        q = polys[i]
        if closed[i]:
            if k:
                q = np.vstack([q[k:-1], q[:k + 1]])
        elif k:
            q = q[::-1]
        out.append(q)
        pos = q[-1]
        done[i] = True
        for p_ in parents[i]:
            wait[p_] -= 1
        if step % 200 == 199:              # przerzedzaj listę punktów już wyciętych
            keep = ~done[own]
            pts, own, vert = pts[keep], own[keep], vert[keep]
    return out


# ------------------------------------------------------------ całość
def _collect(doc: Document, layer: Layer, shapes):
    """Kształty warstwy: (kształt, macierz)."""
    for sh in shapes:
        for s, m in sh.leaves():
            if s.layer == layer.index:
                yield s, m


def build_plan(doc: Document, selected=None, start=(0.0, 0.0)) -> Plan:
    shapes = doc.shapes if selected is None else selected
    tol = max(0.002, float(doc.optimize.get("tolerance", 0.02)))
    ops: list[Op] = []
    warn: list[str] = []
    order = doc.used_layers()
    if doc.optimize.get("by_priority", True):
        order = sorted(order, key=lambda i: -doc.layer(i).priority)
    for li in order:
        layer = doc.layer(li)
        if layer.is_tool or not layer.output:
            continue
        items = list(_collect(doc, layer, shapes))
        if not items:
            continue
        for cut in layer.cuts:
            if not cut.output:
                continue
            try:
                ops.extend(_layer_ops(doc, layer, cut, items, tol, start, warn))
            except ValueError as e:
                warn.append(f"{layer.title}: {e}")
            if ops and ops[-1].kind == "vector" and ops[-1].polys:
                start = tuple(ops[-1].polys[-1][-1])
    return Plan([o for o in ops if o.polys or o.rows], list(dict.fromkeys(warn)))


def _layer_ops(doc, layer, cut: Cut, items, tol, start, warn) -> list[Op]:
    ops: list[Op] = []
    base = dict(cut=cut, layer=layer.index, color=color_rgb(layer.index), name=layer.title)
    images = [(s, m) for s, m in items if s.kind == "image"]
    vectors = [(s, m) for s, m in items if s.kind != "image"]
    if images and cut.mode != "line":
        for s, m in images:
            for vertical in ((False, True) if cut.crosshatch else (abs(cut.angle % 180 - 90) < 1,)):
                rows, gray = image_rows(s, m, cut, vertical, s.power / 100)
                ops.append(Op("vscan" if vertical else "hscan", rows=rows, gray=gray,
                              passes=cut.passes, power_scale=1.0 if gray else s.power / 100, **base))
    elif images:
        warn.append(tr("{a}: obraz na warstwie w trybie Linia został pominięty - ustaw tryb Obraz.", a=layer.title))
    if not vectors:
        return ops
    # moc kształtu różna od 100 % wymaga osobnej operacji
    for scale in sorted({s.power for s, _ in vectors}, reverse=True):
        grp = [(s, m) for s, m in vectors if s.power == scale]
        flat = [(a, s.order, k) for k, (s, m) in enumerate(grp)
                for a, _ in g.flatten(s.path(), m, tol)]
        kw = dict(power_scale=scale / 100, **base)
        if cut.mode in ("fill", "offset", "image"):
            joined = g.chain([a for a, _, _ in flat], 0.05)
            rings = [q for q in joined if g.is_closed(q)]
            if len(rings) < len(joined):
                warn.append(tr("{a}: otwarte kształty nie mogą być wypełnione ({b}).", a=layer.title, b=len(joined) - len(rings)))
            if not rings:
                continue
            if cut.mode == "offset":
                ops.append(Op("vector", polys=offset_fill(rings, cut.interval),
                              passes=cut.passes, **kw))
                continue
            groups = [rings]
            if cut.fill_group == "shape":
                by: dict[int, list] = {}
                for a, _, k in flat:
                    if g.is_closed(a):
                        by.setdefault(k, []).append(a)
                groups = list(by.values())
            ramp = cut.ramp > 0 and cut.mode == "fill"
            if ramp and abs(cut.max_power - cut.min_power) < 0.05:
                warn.append(tr("{a}: stożek nie zadziała, bo moc min. i maks. są takie same. Zmniejsz moc min.",
                               a=layer.title))
                ramp = False
            n_pass = cut.passes if cut.angle_inc else 1
            for gi in range(n_pass):
                base_angle = cut.angle + gi * cut.angle_inc
                for ang in ((base_angle, base_angle + 90) if cut.crosshatch else (base_angle,)):
                    ps = 1 if cut.angle_inc else cut.passes
                    kw["first_pass"] = gi
                    a180 = ang % 180
                    if ramp and min(a180, 180 - a180) >= 0.01 and abs(a180 - 90) >= 0.01:
                        warn.append(tr("{a}: stożek działa tylko przy kącie skanowania 0° albo 90°. Przy innym "
                                       "wypełnienie będzie z pełną mocą.", a=layer.title))
                    for grp_rings in groups:
                        if ramp and min(a180, 180 - a180, abs(a180 - 90)) < 0.01:
                            vertical = abs(a180 - 90) < 0.01
                            rows = ramp_rows(grp_rings, cut, vertical, scale / 100)
                            if rows is not None:
                                ops.append(Op("vscan" if vertical else "hscan", rows=rows, gray=True, passes=ps,
                                              **{**kw, "power_scale": 1.0}))
                                continue
                            warn.append(tr("{a}: stożek nie ma się od czego zacząć. Narysuj ramkę wokół wzoru na tej "
                                           "samej warstwie albo włącz stożek także na zewnątrz.", a=layer.title))
                        if min(a180, 180 - a180) < 0.01:
                            ops.append(Op("hscan", rows=fill_rows(grp_rings, cut, False),
                                          passes=ps, **kw))
                        elif abs(a180 - 90) < 0.01:
                            ops.append(Op("vscan", rows=fill_rows(grp_rings, cut, True),
                                          passes=ps, **kw))
                        else:
                            ops.append(Op("vector", polys=fill_vectors(grp_rings, cut, ang),
                                          passes=ps, **kw))
            continue
        # --- linia
        prio_of = {}
        if any(o for _, o, _ in flat):
            polys = [a for a, _, _ in flat]
            prio_of = {id(a): o for a, o, _ in flat}
        elif doc.optimize.get("chain", True):
            polys = g.chain([a for a, _, _ in flat], 0.05)
        else:
            polys = [a for a, _, _ in flat]
        if cut.kerf:
            closed = [q for q in polys if g.is_closed(q)]
            rest = [q for q in polys if not g.is_closed(q)]
            polys = g.offset_rings(closed, cut.kerf, "mitre") + rest
            prio_of = {}
        if doc.optimize.get("remove_overlaps"):
            polys = g.chain(g.remove_overlaps(polys), 0.02)
            prio_of = {}
        prio = [prio_of.get(id(q), 0) for q in polys] if prio_of else None
        near = abs(cut.kerf) * 1.5 + 0.2                 # tyle mógł się odsunąć kontur od narysowanego
        own = _assign(_marks("start", grp, flat), polys, near)
        polys = [_start_at(q, *own[i][-1]) if i in own else q for i, q in enumerate(polys)]
        fixed = {id(polys[i]) for i in own}
        polys = order_polys(polys, doc.optimize, start, prio, set(own))
        leads = cut.lead_in or cut.lead_out
        if leads:
            polys = [_start_mid_edge(q) if g.is_closed(q) and id(q) not in fixed else q for q in polys]
        tabs = _assign(_marks("tabs", grp, flat), polys, near) if cut.tab_size > 0 else {}
        auto = cut.tab_size > 0 and (cut.tabs or cut.tab_spacing > 0)
        if leads or cut.overcut or tabs or auto:
            depth = g.nesting(polys)[0] if leads else [0] * len(polys)
            new = []
            for i, (q, d) in enumerate(zip(polys, depth)):
                closed, L, gaps = g.is_closed(q), g.poly_len(q), []
                if i in tabs:                            # ręczne mostki zastępują te z ustawień warstwy
                    gaps = [g.nearest_on(q, *pt)[1] for pt in tabs[i]]
                    if L < len(gaps) * cut.tab_size * 1.1:
                        warn.append(tr("{a}: kontur jest za krótki na swoje mostki, zostanie wycięty bez nich.",
                                       a=layer.title))
                        gaps = []
                elif auto and closed:
                    n = _tab_count(q, cut)
                    gaps = [(k + 0.5) * L / n for k in range(n)] if n and L >= n * cut.tab_size * 2 else []
                gaps = _gaps(q, gaps, cut.tab_size, cut.lead_in if closed else 0.0, cut.overcut if closed else 0.0)
                if closed:
                    if cut.overcut > 0:
                        extra = g.split_by_length(q, [(cut.overcut, 1e12)])
                        if extra:
                            q = np.vstack([q, extra[0][1:]])
                    if leads:
                        q = _leads(q, d % 2 == 0, cut.lead_in, cut.lead_out)
                new += g.split_by_length(q, gaps) if gaps else [q]
            polys = new
        if cut.perf:
            polys = [p for q in polys for p in _perforate(q, cut.perf_on, cut.perf_off)]
        ops.append(Op("vector", polys=polys, passes=cut.passes, **kw))
    return ops


# ------------------------------------------------------------ czas i statystyka
def _vector_time(q: np.ndarray, v: float, acc: float, corner: float) -> float:
    """Czas przejazdu łamanej z ograniczeniem prędkości na narożnikach (look-ahead)."""
    d = np.diff(q, axis=0)
    L = np.hypot(d[:, 0], d[:, 1])
    ok = L > 1e-9
    d, L = d[ok], L[ok]
    n = len(L)
    if not n:
        return 0.0
    u = d / L[:, None]
    lim = np.zeros(n + 1)
    if n > 1:
        dv = np.hypot(*(u[1:] - u[:-1]).T)
        lim[1:-1] = np.minimum(v, corner / np.maximum(dv, 1e-6))
    vj = lim.tolist()
    Ll = L.tolist()
    for i in range(n - 1, -1, -1):
        vj[i] = min(vj[i], math.sqrt(vj[i + 1] ** 2 + 2 * acc * Ll[i]))
    t = 0.0
    for i in range(n):
        vj[i + 1] = min(vj[i + 1], math.sqrt(vj[i] ** 2 + 2 * acc * Ll[i]))
        a, b = vj[i], vj[i + 1]
        peak = min(v, math.sqrt((2 * acc * Ll[i] + a * a + b * b) / 2))
        s = (2 * peak * peak - a * a - b * b) / (2 * acc)
        t += (2 * peak - a - b) / acc + max(0.0, Ll[i] - s) / peak
    return t


def _rapid_time(d: float, v: float, acc: float) -> float:
    if d <= 0:
        return 0.0
    return 2 * math.sqrt(d / acc) if d < v * v / acc else d / v + v / acc


def estimate(plan: Plan, dev, start=(0.0, 0.0)) -> dict:
    cut_len = rapid = t = z = 0.0
    pos = start
    per_op = []
    for o in plan.ops:
        t0 = t
        v = max(0.1, o.cut.speed)
        if o.kind == "vector":
            acc = dev.acc_cut
            first = True
            ct = cl = rl = rt = 0.0
            for q in o.polys:
                d = math.dist(pos, q[0])
                rl += d
                rt += _rapid_time(d, dev.rapid_speed, dev.acc_rapid)
                cl += g.poly_len(q)
                ct += _vector_time(q, v, acc, dev.corner_speed)
                ct += (o.cut.on_delay + o.cut.off_delay) / 1000
                pos = tuple(q[-1])
                first = False
            if not first:
                cut_len += cl * o.passes
                rapid += rl * o.passes
                t += (ct + rt) * o.passes
        else:
            over = dev.scan_run(v, o.kind == "hscan")
            for r in o.rows:
                w = abs(float(r.e[-1] - r.e[0]))
                on = float(np.abs(np.diff(r.e))[r.on > 0].sum())
                cut_len += on * o.passes
                rapid += (w - on + 2 * over) * o.passes
                once = w / v + 4 * over / v
                t += once * o.passes
                if not o.cut.bidir:                      # M2 wraca z tą samą prędkością
                    t += (once if dev.kind == "m2" else _rapid_time(w, dev.rapid_speed, dev.acc_rapid)) * o.passes
            if o.rows:
                r = o.rows[-1]
                pos = (float(r.e[-1]), r.c) if o.kind == "hscan" else (r.c, float(r.e[-1]))
        if zs := [z_depth(o, k) for k in range(max(1, o.passes))] if dev.job_z else []:
            t += sum(abs(b - a) for a, b in zip([z, *zs], zs)) / max(0.1, dev.z_speed)
            z = zs[-1]
        per_op.append(t - t0)
    return {"time": t, "cut": cut_len, "rapid": rapid, "per_op": per_op}


def fmt_time(s: float) -> str:
    s = int(round(s))
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
