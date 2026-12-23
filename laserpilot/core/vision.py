"""Widzenie: znaczniki druku na obrazie z kamery, kalibracja kamery i dopasowanie projektu.

Układ współrzędnych to układ dokumentu [mm]: X w prawo, Y w stronę operatora.
Kamera jedzie z głowicą. Punkt widoczny w pikselu p leży na stole w miejscu
    głowica + offset + M · (p - środek obrazu)
gdzie M (2x2) opisuje skalę i obrót kamery, a offset to odległość środka obrazu od plamki.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from ..i18n import tr
from . import geometry as g
from .model import Shape

KINDS = ("disc", "ring", "cross", "square")
FITS = ("auto", "shift", "rigid", "similar", "affine", "persp")
NEED = {"shift": 1, "rigid": 2, "similar": 2, "affine": 3, "persp": 4}


class VisionError(ValueError):
    pass


@dataclass
class Mark:
    x: float                 # środek [px]
    y: float
    size: float              # średnica koła / bok kwadratu / długość ramienia krzyża [px]
    score: float


# ------------------------------------------------------------ wykrywanie
def to_gray(frame: np.ndarray) -> np.ndarray:
    return frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def _flat(a: np.ndarray, size: float) -> np.ndarray:
    """Jasność względem najbliższego papieru (0-1): usuwa cień i nierówne oświetlenie."""
    k = max(1, int(max(a.shape) / 320))
    s = cv2.resize(a, None, fx=1 / k, fy=1 / k, interpolation=cv2.INTER_AREA)
    n = max(5, int(size * 1.6 / k) | 1)
    bg = cv2.dilate(cv2.medianBlur(s, 3), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (n, n)))
    bg = cv2.GaussianBlur(bg, (0, 0), n / 3)
    bg = cv2.resize(bg, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    return np.clip(a / np.maximum(bg, 12), 0, 1.2)


def _shape_ok(kind: str, c, hole_area: float, mask: np.ndarray) -> tuple[float, float] | None:
    """(rozmiar, jakość 0-1) konturu, jeśli pasuje do rodzaju znacznika."""
    area = cv2.contourArea(c)
    if area < 30 or len(c) < 8:
        return None
    (cx, cy), (rw, rh), ang = cv2.minAreaRect(c)
    if min(rw, rh) < 5 or min(rw, rh) / max(rw, rh) < 0.72:
        return None
    if kind in ("disc", "ring"):
        (_, _), (a, b), _ = cv2.fitEllipse(c)
        fill = area / (math.pi / 4 * a * b) if a * b > 0 else 0
        hull = cv2.contourArea(cv2.convexHull(c))
        solid = area / hull if hull else 0
        if not 0.93 < fill < 1.07 or solid < 0.93 or min(a, b) / max(a, b) < 0.72:
            return None
        holes = hole_area / area
        if (kind == "disc") == (holes > 0.2):
            return None
        return math.sqrt(a * b), solid * min(a, b) / max(a, b) * (1 - abs(1 - fill) * 4)
    if kind == "square":
        ext = area / (rw * rh)
        ap = cv2.approxPolyDP(c, 0.06 * cv2.arcLength(c, True), True)
        if ext < 0.86 or len(ap) != 4 or hole_area > 0.2 * area:
            return None
        return math.sqrt(area), ext * min(rw, rh) / max(rw, rh)
    # krzyż: symetryczny po obrocie o 90°, środek ciemny, narożniki jasne
    ext = area / (rw * rh)
    m = cv2.moments(c)
    mx, my = m["m10"] / m["m00"], m["m01"] / m["m00"]
    r = max(rw, rh) / 2
    if not 0.05 < ext < 0.62 or math.hypot(mx - cx, my - cy) > 0.2 * r:
        return None
    n = 64
    k = n / (2.3 * r)
    A = np.array([[k, 0, n / 2 - k * mx], [0, k, n / 2 - k * my]], np.float32)
    x, y, w, h = cv2.boundingRect(c)
    own = np.zeros((h + 2, w + 2), np.uint8)
    cv2.drawContours(own, [c - [x - 1, y - 1]], -1, 255, -1)
    A[:, 2] += A[:, :2] @ np.array([x - 1, y - 1], np.float32)
    p = cv2.warpAffine(own, A, (n, n), flags=cv2.INTER_AREA) > 100
    q = np.rot90(p)
    u = np.logical_or(p, q).sum()
    iou = np.logical_and(p, q).sum() / u if u else 0
    if iou < 0.55 or not p[n // 2 - 1:n // 2 + 1, n // 2 - 1:n // 2 + 1].any():
        return None
    return 2 * r / _cross_stretch(c, mx, my, r), iou


def _cross_stretch(c, mx, my, r) -> float:
    """minAreaRect krzyża bywa ustawiony po przekątnej (bok = L·√2/2 + ...): zmierz ramiona."""
    d = np.hypot(c[:, 0, 0] - mx, c[:, 0, 1] - my)
    return r / float(np.quantile(d, 0.98)) if d.size else 1.0


def _refine(a: np.ndarray, m: Mark, kind: str) -> Mark | None:
    """Środek z dokładnością ułamka piksela na obrazie w pełnej rozdzielczości."""
    r = m.size * (0.5 if kind != "square" else 0.71)
    h = int(math.ceil(r * 1.45 + 3))
    x0, y0 = int(round(m.x)) - h, int(round(m.y)) - h
    x1, y1 = x0 + 2 * h + 1, y0 + 2 * h + 1
    if x0 < 0 or y0 < 0 or x1 > a.shape[1] or y1 > a.shape[0]:
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(a.shape[1], x1), min(a.shape[0], y1)
    p = a[y0:y1, x0:x1]
    if p.size < 80:
        return None
    k = min(8, max(1, math.ceil(160 / max(p.shape))))
    q = cv2.resize(p, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC) if k > 1 else p
    q = cv2.GaussianBlur(q, (0, 0), 0.6 * k)
    yy, xx = np.mgrid[0:q.shape[0], 0:q.shape[1]]
    cx, cy = (m.x - x0 + 0.5) * k - 0.5, (m.y - y0 + 0.5) * k - 0.5
    d = np.hypot(xx - cx, yy - cy)
    paper = d > r * k * 1.15
    if paper.sum() < 20:
        return None
    hi = float(np.median(q[paper]))
    lo = float(np.percentile(q[d < r * k], 10))
    if hi - lo < 25:
        return None
    t = (hi + lo) / 2
    found, _ = cv2.findContours((q < t).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    best = None
    for c in found:
        if len(c) < 12:
            continue
        mo = cv2.moments(c)
        if mo["m00"] <= 0:
            continue
        e = math.hypot(mo["m10"] / mo["m00"] - cx, mo["m01"] / mo["m00"] - cy) - math.sqrt(mo["m00"])
        if best is None or e < best[0]:
            best = e, c, mo
    if best is None:
        return None
    _, c, mo = best
    if kind in ("disc", "ring"):
        (ex, ey), (ea, eb), _ = cv2.fitEllipse(c)
        size = math.sqrt(ea * eb) / k
    else:
        ex, ey, size = mo["m10"] / mo["m00"], mo["m01"] / mo["m00"], m.size
    X, Y = (ex + 0.5) / k - 0.5 + x0, (ey + 0.5) / k - 0.5 + y0
    if math.hypot(X - m.x, Y - m.y) > max(2.0, 0.2 * m.size):
        return None
    return Mark(X, Y, size, m.score * min(1.0, (hi - lo) / 90))


def detect(frame: np.ndarray, kind="disc", size: float | None = None, tol=0.3,
           dark=True) -> list[Mark]:
    """Znaczniki na obrazie, od najpewniejszego. size = spodziewany rozmiar w pikselach."""
    a = to_gray(frame)
    if not dark:
        a = 255 - a
    H, W = a.shape
    k = min(1.0, 1100 / max(H, W))
    if size and size * k < 14:
        k = min(1.0, 14 / size)
    s = cv2.resize(a, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else a
    s = cv2.GaussianBlur(s, (0, 0), 0.8)
    want = size * k if size else None
    out: list[Mark] = []
    for guess in ([want] if want else [min(s.shape) * 0.12, min(s.shape) * 0.4]):
        n = _flat(s, guess)
        for t in (0.72, 0.6, 0.48, 0.35):
            m = (n < t).astype(np.uint8)
            if kind == "ring":
                m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
            cs, hi = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
            if hi is None:
                continue
            for i, c in enumerate(cs):
                if hi[0][i][3] >= 0:
                    continue
                x, y, w, h = cv2.boundingRect(c)
                if x <= 1 or y <= 1 or x + w >= s.shape[1] - 1 or y + h >= s.shape[0] - 1:
                    continue                                    # znacznik ucięty krawędzią obrazu
                if max(w, h) < 8 or (want and not 0.4 * want < max(w, h) < 2 * want):
                    continue
                hole, j = 0.0, hi[0][i][2]
                while j >= 0:
                    hole += cv2.contourArea(cs[j])
                    j = hi[0][j][0]
                r = _shape_ok(kind, c, hole, m)
                if r is None or (want and abs(r[0] / want - 1) > tol):
                    continue
                mo = cv2.moments(c)
                fit = 1 - abs(r[0] / want - 1) if want else 1.0
                out.append(Mark((mo["m10"] / mo["m00"] + 0.5) / k - 0.5,
                                (mo["m01"] / mo["m00"] + 0.5) / k - 0.5, r[0] / k, r[1] * fit))
    uniq: list[Mark] = []
    for m in sorted(out, key=lambda q: -q.score):
        if all(math.hypot(m.x - u.x, m.y - u.y) > 0.4 * max(m.size, u.size) for u in uniq):
            uniq.append(m)
    res = [q for q in (_refine(a, m, kind) for m in uniq[:40]) if q]
    return sorted(res, key=lambda q: -q.score)


def nearest(marks, x, y) -> Mark | None:
    good = [m for m in marks if m.score > 0.3 * marks[0].score] if marks else []
    return min(good, key=lambda m: math.hypot(m.x - x, m.y - y), default=None)


# ------------------------------------------------------------ kamera na głowicy
@dataclass
class HeadCam:
    m: tuple = ()                        # (a, b, c, d): mm = [[a, b], [c, d]] · px
    size: tuple = (0, 0)                 # rozdzielczość, dla której policzono m
    dx: float = 0.0                      # środek obrazu względem plamki [mm]
    dy: float = 0.0

    @property
    def ready(self) -> bool:
        return len(self.m) == 4 and abs(self.m[0] * self.m[3] - self.m[1] * self.m[2]) > 1e-12

    def matrix(self, w: int) -> np.ndarray:
        if not self.ready:
            raise VisionError(tr("Kamera nie jest skalibrowana."))
        return np.array(self.m, float).reshape(2, 2) * (self.size[0] / w if self.size[0] else 1)

    def scale(self, w: int) -> float:
        """Milimetry na piksel."""
        return math.sqrt(abs(np.linalg.det(self.matrix(w))))

    def view(self, w: int, h: int) -> tuple[float, float]:
        """Wymiary pola widzenia w osiach dokumentu [mm]."""
        q = np.abs(self.matrix(w)) @ [w, h]
        return float(q[0]), float(q[1])

    def rel(self, x, y, w, h) -> tuple[float, float]:
        """Położenie piksela względem środka obrazu [mm]."""
        v = self.matrix(w) @ [x - (w - 1) / 2, y - (h - 1) / 2]
        return float(v[0]), float(v[1])

    def locate(self, head, x, y, w, h) -> tuple[float, float]:
        """Miejsce na stole widoczne w pikselu (x, y)."""
        r = self.rel(x, y, w, h)
        return head[0] + self.dx + r[0], head[1] + self.dy + r[1]


def solve_matrix(heads, pix, w, h) -> tuple[tuple, float]:
    """M z obserwacji jednego nieruchomego znacznika z kilku pozycji głowicy.

    znacznik = H + offset + M·(p - c), czyli  H = b - M·(p - c). Zwraca (M, błąd RMS w mm).
    """
    P = np.array(pix, float) - [(w - 1) / 2, (h - 1) / 2]
    H = np.array(heads, float)
    if len(P) < 3:
        raise VisionError(tr("Za mało pomiarów do kalibracji."))
    A = np.hstack([-P, np.ones((len(P), 1))])
    sol, _, rank, _ = np.linalg.lstsq(A, H, rcond=None)
    if rank < 3:
        raise VisionError(tr("Kalibracja nieudana: znacznik nie przesunął się na obrazie."))
    M = sol[:2].T
    err = A @ sol - H
    sx, sy = np.linalg.norm(M[:, 0]), np.linalg.norm(M[:, 1])
    if min(sx, sy) < 1e-6 or not 0.8 < sx / sy < 1.25 or abs(M[:, 0] @ M[:, 1]) > 0.2 * sx * sy:
        raise VisionError(tr("Kalibracja nieudana: obraz nie przesuwał się zgodnie z ruchem głowicy. "
                             "Sprawdź, czy kamera jest sztywno zamocowana."))
    return tuple(float(v) for v in M.ravel()), float(np.sqrt((err ** 2).sum(1).mean()))


# ------------------------------------------------------------ dopasowanie
@dataclass
class Fit:
    kind: str
    h: np.ndarray                        # homografia 3x3 (dla afinicznych ostatni wiersz 0 0 1)
    errors: list = field(default_factory=list)
    shift: tuple = (0.0, 0.0)            # ręczna korekta linii cięcia

    def map(self, q) -> np.ndarray:
        q = np.asarray(q, float).reshape(-1, 2)
        v = np.hstack([q, np.ones((len(q), 1))]) @ self.h.T
        return v[:, :2] / v[:, 2:3] + self.shift

    @property
    def max_error(self) -> float:
        return max(self.errors, default=0.0)

    @property
    def angle(self) -> float:
        return math.degrees(math.atan2(self.h[1, 0], self.h[0, 0]))

    @property
    def scales(self) -> tuple[float, float]:
        return (float(np.hypot(self.h[0, 0], self.h[1, 0])), float(np.hypot(self.h[0, 1], self.h[1, 1])))


def pick_fit(n: int, kind="auto") -> str:
    if kind == "auto":
        return "affine" if n >= 3 else "similar" if n == 2 else "shift"
    return kind


def fit_marks(design, found, kind="auto", max_scale=0.05) -> Fit:
    """Przekształcenie projekt -> stół z par punktów (najmniejsze kwadraty)."""
    P, Q = np.array(design, float).reshape(-1, 2), np.array(found, float).reshape(-1, 2)
    n = len(P)
    if n != len(Q) or n < 1:
        raise VisionError(tr("Brak zmierzonych znaczników."))
    kind = pick_fit(n, kind)
    if n < NEED[kind]:
        raise VisionError(tr("To dopasowanie wymaga co najmniej {n} znaczników.", n=NEED[kind]))
    pc, qc = P.mean(0), Q.mean(0)
    p, q = P - pc, Q - qc
    H = np.eye(3)
    if kind != "shift":
        spread = float(np.abs(p).max())
        if spread < 1:
            raise VisionError(tr("Znaczniki są zbyt blisko siebie."))
    if kind == "shift":
        A = np.eye(2)
    elif kind in ("rigid", "similar"):
        a, b = p[:, 0] + 1j * p[:, 1], q[:, 0] + 1j * q[:, 1]
        z = (np.conj(a) @ b) / (np.conj(a) @ a).real
        if kind == "rigid":
            z = z / abs(z)
        A = np.array([[z.real, -z.imag], [z.imag, z.real]])
    else:
        sv = np.linalg.svd(p, compute_uv=False)
        if sv[1] < 0.05 * sv[0]:
            raise VisionError(tr("Znaczniki leżą na jednej linii. Wybierz dopasowanie „obrót i skala”."))
        A = np.linalg.lstsq(p, q, rcond=None)[0].T
    H[:2, :2], H[:2, 2] = A, qc - A @ pc
    if kind == "persp":
        s = float(np.abs(p).max())
        h, _ = cv2.findHomography((p / s).astype(np.float64), (q / s).astype(np.float64), 0)
        if h is None:
            raise VisionError(tr("Nie udało się policzyć dopasowania. Sprawdź położenie znaczników."))
        T = lambda c, k: np.array([[k, 0, -k * c[0]], [0, k, -k * c[1]], [0, 0, 1]])      # noqa: E731
        H = np.linalg.inv(T(qc, 1 / s)) @ h @ T(pc, 1 / s)
        H /= H[2, 2]
    f = Fit(kind, H)
    f.errors = [float(e) for e in np.hypot(*(f.map(P) - Q).T)]
    if kind != "shift":
        det = np.linalg.det(H[:2, :2])
        if det <= 0 or any(abs(s - 1) > max_scale for s in f.scales):
            raise VisionError(tr("Rozstaw zmierzonych znaczników nie zgadza się z projektem. Sprawdź ich "
                                 "kolejność, wielkość wydruku i kalibrację kamery."))
    return f


# ------------------------------------------------------------ znaczniki w projekcie
def design_marks(shapes, kind="disc", size=6.0, tol=0.12) -> list[tuple[float, float, Shape]]:
    """Kształty projektu wyglądające jak znaczniki: (x, y, kształt)."""
    out = []
    for top in shapes:
        for s, m in top.leaves():
            if s.kind in ("image", "text"):
                continue
            pol = g.flatten(s.path(), m, 0.02)
            if not pol or len(pol) > 4:
                continue
            q = np.vstack([a for a, _ in pol])
            lo, hi = q.min(0), q.max(0)
            w, h = hi - lo
            c = (lo + hi) / 2
            if max(w, h) <= 0 or min(w, h) / max(w, h) < 0.95:
                continue
            if kind in ("disc", "ring"):
                big = max(pol, key=lambda a: np.ptp(a[0], axis=0).max())
                r = np.hypot(*(big[0] - c).T)
                ok = big[1] and len(big[0]) >= 8 and np.ptp(r) < 0.06 * size
                d = 2 * float(r.mean())
            elif kind == "square":
                a, closed = pol[0]
                e = np.hypot(*np.diff(a, axis=0).T)
                d = float(e.mean()) if len(e) else 0
                ok = len(pol) == 1 and closed and len(a) == 5 and np.ptp(e) < 0.05 * size
            else:
                d = float(max(np.hypot(*np.ptp(a, axis=0)) for a, _ in pol))
                near = min(np.hypot(*(q - c).T).min(), min(_seg_dist(a, c) for a, _ in pol))
                ok = near < 0.12 * size and not (len(pol) == 1 and pol[0][1] and len(pol[0][0]) == 5)
                corner = [np.hypot(*(q - v).T).min() for v in (lo, hi, (lo[0], hi[1]), (hi[0], lo[1]))]
                ok = ok and (min(corner) > 0.2 * size or len(pol) == 2)
            if ok and abs(d / size - 1) <= tol and \
                    all(math.hypot(c[0] - x, c[1] - y) > 0.3 * size for x, y, _ in out):
                out.append((float(c[0]), float(c[1]), s))
    return out


def _seg_dist(a: np.ndarray, c) -> float:
    d = 1e9
    for p, q in zip(a[:-1], a[1:]):
        v = q - p
        t = np.clip(((c - p) @ v) / max(1e-12, v @ v), 0, 1)
        d = min(d, float(np.hypot(*(p + t * v - c))))
    return d


def order_marks(pts, start=0) -> list[int]:
    """Kolejność pomiaru: od znacznika startowego zawsze do najbliższego."""
    left, out = set(range(len(pts))), []
    i = start if 0 <= start < len(pts) else 0
    while left:
        out.append(i)
        left.discard(i)
        if left:
            i = min(left, key=lambda j: math.dist(pts[i], pts[j]))
    return out


def make_marks(bbox, kind="disc", size=6.0, margin=8.0, n=4, layer=0) -> list[Shape]:
    """Znaczniki wokół prostokąta. Czwarty jest odsunięty, więc arkusza nie da się położyć odwrotnie."""
    x0, y0, x1, y1 = bbox
    k = margin + size / 2
    pts = [(x0 - k, y1 + k), (x1 + k, y1 + k), (x1 + k, y0 - k), (x0 - k, y0 - k)]
    if n >= 4:
        d = min(2.5 * size, (y1 - y0) / 3)
        pts[3] = (x0 - k, y0 - k + d)
    out = []
    for x, y in pts[:n]:
        r = size / 2
        if kind == "square":
            s = Shape.rect(x - r, y - r, size, size, 0, layer)
        elif kind == "cross":
            s = Shape.path_shape(g.path_from_points([(x - r, y), (x + r, y)])
                                 + g.path_from_points([(x, y - r), (x, y + r)]), layer)
        else:
            s = Shape.ellipse(x, y, r, r, layer)
        out.append(s)
    return out


# ------------------------------------------------------------ pomiar ruchem głowicy
class Seeker:
    """Najeżdża kamerą na znaczniki. Nie wie nic o Qt ani o sterowniku.

    rig: goto(x, y), pos() -> (x, y), grab() -> obraz po uspokojeniu głowicy, note(tekst).
    """
    CENTER = 0.15                        # od tej odległości [mm] nie trzeba już dojeżdżać

    def __init__(self, rig, cam: HeadCam, kind="disc", size=6.0, tol=0.3, dark=True, reach=40.0,
                 bed=(900.0, 600.0)):
        self.rig, self.cam, self.kind, self.size, self.tol = rig, cam, kind, size, tol
        self.dark, self.reach, self.bed = dark, reach, bed

    def _find(self, frame, near=None):
        h, w = frame.shape[:2]
        px = self.size / self.cam.scale(w) if self.cam.ready else None
        x, y = near or ((w - 1) / 2, (h - 1) / 2)
        return nearest(detect(frame, self.kind, px, self.tol, self.dark), x, y)

    def inside(self, x, y) -> bool:
        return -1e-6 <= x <= self.bed[0] + 1e-6 and -1e-6 <= y <= self.bed[1] + 1e-6

    # ---------------------------------------- kalibracja
    def calibrate(self) -> tuple[HeadCam, float]:
        """Mierzy skalę i obrót kamery, przesuwając ją nad jednym znacznikiem. Laser jest wyłączony."""
        fr = self.rig.grab()
        h, w = fr.shape[:2]
        c = ((w - 1) / 2, (h - 1) / 2)
        a = nearest(detect(fr, self.kind, None, 1, self.dark), *c)
        if a is None:
            raise VisionError(tr("Nie widzę znacznika. Ustaw kamerę nad pojedynczym znacznikiem i popraw "
                                 "ostrość oraz oświetlenie."))
        mm = self.size / a.size
        home = self.rig.pos()
        view = min(w, h) * mm

        def look(x, y, last):
            if not self.inside(x, y):
                raise VisionError(tr("Kalibracja wymaga miejsca na ruch głowicy. Odsuń znacznik od "
                                     "krawędzi stołu."))
            self.rig.goto(x, y)
            f = self.rig.grab()
            m = nearest(detect(f, self.kind, a.size, 0.35, self.dark), *last)
            if m is None:
                raise VisionError(tr("Zgubiłem znacznik podczas kalibracji. Popraw oświetlenie i spróbuj "
                                     "ponownie."))
            return self.rig.pos(), (m.x, m.y)

        self.rig.note(tr("Kalibracja: rozpoznaję kierunek kamery..."))
        s = 0.07 * view
        obs = [(home, (a.x, a.y))]
        for dx, dy in ((s, 0), (0, s)):
            obs.append(look(home[0] + dx, home[1] + dy, (a.x, a.y)))
        M, _ = solve_matrix([o[0] for o in obs], [o[1] for o in obs], w, h)
        rough = HeadCam(M, (w, h), self.cam.dx, self.cam.dy)
        r = rough.rel(a.x, a.y, w, h)
        mid = home[0] + r[0], home[1] + r[1]
        self.rig.note(tr("Kalibracja: dokładny pomiar..."))
        room = 0.5 * view - 0.75 * self.size
        s = max(0.12 * view, min(0.3 * view, room))
        Mi = np.linalg.inv(rough.matrix(w))
        obs = []
        for dx, dy in ((0, 0), (s, 0), (s, s), (0, s), (-s, s), (-s, 0), (-s, -s), (0, -s), (s, -s)):
            x, y = mid[0] + dx, mid[1] + dy
            if not self.inside(x, y):
                continue
            e = np.array(c) - Mi @ [dx, dy]
            obs.append(look(x, y, tuple(e)))
        M, rms = solve_matrix([o[0] for o in obs], [o[1] for o in obs], w, h)
        self.rig.goto(*mid)
        if rms > 0.1 * self.size:
            raise VisionError(tr("Kalibracja niedokładna (błąd {e:.2f} mm). Sprawdź zamocowanie kamery i "
                                 "ostrość.", e=rms))
        return HeadCam(M, (w, h), self.cam.dx, self.cam.dy), rms

    # ---------------------------------------- pomiar jednego znacznika
    def measure(self, x, y) -> tuple[float, float]:
        """Dokładne położenie znacznika spodziewanego w (x, y)."""
        hx, hy = x - self.cam.dx, y - self.cam.dy
        if not self.inside(hx, hy):
            raise VisionError(tr("Kamera nie sięga do znacznika przy X {x:.0f}, Y {y:.0f}. Odsuń arkusz od "
                                 "krawędzi stołu.", x=x, y=y))
        m = None
        for i, (dx, dy) in enumerate(self._spiral()):
            if not self.inside(hx + dx, hy + dy):
                continue
            if i == 1:
                self.rig.note(tr("Szukam znacznika w pobliżu..."))
            self.rig.goto(hx + dx, hy + dy)
            f = self.rig.grab()
            m = self._find(f)
            if m:
                break
        if m is None:
            raise VisionError(tr("Nie znalazłem znacznika w pobliżu X {x:.0f}, Y {y:.0f}.", x=x, y=y))
        for _ in range(5):
            h, w = f.shape[:2]
            px, py = self.rig.pos()
            r = self.cam.rel(m.x, m.y, w, h)
            if math.hypot(*r) < self.CENTER or not self.inside(px + r[0], py + r[1]):
                break
            self.rig.goto(px + r[0], py + r[1])
            f = self.rig.grab()
            m = self._find(f)
            if m is None:
                raise VisionError(tr("Zgubiłem znacznik podczas najazdu. Popraw ostrość i oświetlenie."))
        head = self.rig.pos()
        pts = []
        for k in range(3):
            if k:
                f = self.rig.grab(quick=True)
                m = self._find(f)
            if m:
                h, w = f.shape[:2]
                pts.append(self.cam.locate(head, m.x, m.y, w, h))
        q = np.median(np.array(pts), axis=0)
        return float(q[0]), float(q[1])

    def _spiral(self):
        """Kolejne przesunięcia kamery: środek, potem coraz szersze kwadraty z zakładką."""
        yield 0.0, 0.0
        vw, vh = self.cam.view(*self._wh())
        sx, sy = max(2.0, 0.75 * vw - self.size), max(2.0, 0.75 * vh - self.size)
        n = max(math.ceil(self.reach / sx), math.ceil(self.reach / sy))
        for r in range(1, n + 1):
            ring = [(i, j) for i in range(-r, r + 1) for j in range(-r, r + 1) if max(abs(i), abs(j)) == r]
            ring.sort(key=lambda v: math.atan2(v[1], v[0]))
            for i, j in ring:
                if abs(i * sx) <= self.reach + sx / 2 and abs(j * sy) <= self.reach + sy / 2:
                    yield i * sx, j * sy

    def _wh(self):
        return self.cam.size

    # ---------------------------------------- wszystkie znaczniki
    def run(self, design, first, on_mark=None, kind="auto") -> list[tuple[float, float]]:
        """design: znaczniki w kolejności pomiaru. first: przybliżone miejsce pierwszego z nich."""
        found: list[tuple[float, float]] = []
        for i, d in enumerate(design):
            if i == 0:
                e = first
            elif i == 1:
                e = found[0][0] + d[0] - design[0][0], found[0][1] + d[1] - design[0][1]
            else:
                f = fit_marks(design[:i], found, "similar", 0.2)
                e = tuple(f.map([d])[0])
            self.rig.note(tr("Szukam znacznika {i} z {n}...", i=i + 1, n=len(design)))
            found.append(self.measure(*e))
            if on_mark:
                on_mark(i, found[-1])
        return found


# ------------------------------------------------------------ skan stołu
def scan_grid(area, cam: HeadCam, bed) -> list[tuple[float, float]]:
    """Pozycje głowicy, z których kamera obejrzy cały prostokąt area (z zakładką 20%)."""
    x0, y0, x1, y1 = area
    vw, vh = cam.view(*cam.size)
    # obrócona kamera widzi pewny prostokąt mniejszy niż obrys pola
    a = abs(math.sin(2 * math.atan2(cam.m[2], cam.m[0])))
    vw, vh = vw * (1 - 0.35 * a), vh * (1 - 0.35 * a)

    def axis(lo, hi, v, off, lim):
        n = max(1, math.ceil((hi - lo) / (0.8 * v)))
        k = (hi - lo) / n
        return [min(max(lo + (i + 0.5) * k - off, 0.0), lim) for i in range(n)]
    xs, ys = axis(x0, x1, vw, cam.dx, bed[0]), axis(y0, y1, vh, cam.dy, bed[1])
    return [(x, y) for j, y in enumerate(ys) for x in (xs if j % 2 == 0 else xs[::-1])]


class Mosaic:
    """Składa ujęcia z kamery w jeden obraz w skali stołu."""

    def __init__(self, area, cam: HeadCam, limit=4000):
        self.area, self.cam = area, cam
        x0, y0, x1, y1 = area
        self.k = min(1 / cam.scale(cam.size[0]), 12.0, limit / max(x1 - x0, y1 - y0))
        self.w, self.h = max(8, round((x1 - x0) * self.k)), max(8, round((y1 - y0) * self.k))
        self.sum = np.zeros((self.h, self.w, 3), np.float32)
        self.wgt = np.zeros((self.h, self.w), np.float32)

    def add(self, frame, head) -> None:
        if frame.ndim == 2:
            frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        h, w = frame.shape[:2]
        M = self.cam.matrix(w)
        o = np.array(self.cam.locate(head, 0, 0, w, h)) - self.area[:2]
        A = np.hstack([M * self.k, (o * self.k)[:, None]]).astype(np.float32)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        # środek obrazu jest najmniej zniekształcony, więc waży najwięcej
        v = np.clip(1.02 - np.maximum(np.abs(xx / (w - 1) - 0.5), np.abs(yy / (h - 1) - 0.5)) * 2, 0.02, 1) ** 2
        im = cv2.warpAffine(frame.astype(np.float32) * v[..., None], A, (self.w, self.h), flags=cv2.INTER_LINEAR)
        ww = cv2.warpAffine(v, A, (self.w, self.h), flags=cv2.INTER_LINEAR)
        self.sum += im
        self.wgt += ww

    def image(self) -> np.ndarray:
        w = np.maximum(self.wgt, 1e-6)[..., None]
        a = self.sum / w
        a[self.wgt < 1e-3] = 255
        return np.ascontiguousarray(np.clip(a, 0, 255).astype(np.uint8))
