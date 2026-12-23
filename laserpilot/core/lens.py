"""Korekcja obiektywu szerokokątnego kamery nad stołem.

Kilkanaście zdjęć wydrukowanej szachownicy wystarcza, żeby policzyć, jak obiektyw wygina obraz. Skala wydruku
nie ma znaczenia, plansza musi być tylko płaska. Dopasowujemy dwa opisy (zwykły i „rybie oko”) i zostawiamy ten,
który lepiej pasuje do zdjęć i jest jednoznaczny w całym kadrze.

Obraz „idealny” to taki, jaki dałby obiektyw bez zniekształceń, z tą samą ogniskową. W nim proste są proste,
więc homografia z czterech punktów stołu jest dokładna na całym polu.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

BOARD = (9, 6)                       # wewnętrzne narożniki szachownicy (10 × 7 pól)
MIN_SHOTS, GOOD_SHOTS = 6, 12
FAR = 3.0                            # dalej od osi (tangens kąta, ok. 72°) obraz idealny nie ma sensu


def _pts(p) -> np.ndarray:
    return np.asarray(p, np.float64).reshape(-1, 1, 2)


@dataclass
class Lens:
    model: str                       # normal | fisheye
    K: np.ndarray
    D: np.ndarray
    size: tuple[int, int]            # rozdzielczość zdjęć, z których policzono korekcję
    rms: float = 0.0                 # średni błąd dopasowania [piksele]

    @classmethod
    def from_dict(cls, d) -> "Lens | None":
        try:
            return cls(str(d["model"]), np.array(d["k"], float).reshape(3, 3), np.array(d["d"], float).ravel(),
                       (int(d["size"][0]), int(d["size"][1])), float(d.get("rms", 0)))
        except (KeyError, TypeError, ValueError, IndexError):
            return None

    def to_dict(self) -> dict:
        return {"model": self.model, "k": [float(v) for v in self.K.ravel()], "d": [float(v) for v in self.D.ravel()],
                "size": list(self.size), "rms": round(float(self.rms), 4)}

    def ideal(self, pts) -> np.ndarray:
        """Punkty zdjęcia -> obraz idealny (NaN, gdy leżą poza zasięgiem opisu)."""
        p = _pts(pts)
        crit = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 200, 1e-10)
        f = cv2.fisheye.undistortPoints if self.model == "fisheye" else cv2.undistortPoints
        with np.errstate(all="ignore"):
            n = f(p, self.K, self.D, criteria=crit).reshape(-1, 2)
            n[~np.isfinite(n).all(axis=1) | (np.hypot(n[:, 0], n[:, 1]) > 1e3)] = np.nan
            q = n * (self.K[0, 0], self.K[1, 1]) + (self.K[0, 2], self.K[1, 2])
            q[~(np.hypot(*(self.raw(q) - p.reshape(-1, 2)).T) < 1.0)] = np.nan
        return q

    def raw(self, pts) -> np.ndarray:
        """Obraz idealny -> miejsce na zdjęciu."""
        n = (np.asarray(pts, float).reshape(-1, 2) - (self.K[0, 2], self.K[1, 2])) / (self.K[0, 0], self.K[1, 1])
        if self.model == "fisheye":
            return cv2.fisheye.distortPoints(_pts(n), self.K, self.D).reshape(-1, 2)
        p = np.column_stack([n, np.ones(len(n))]).reshape(-1, 1, 3)
        return cv2.projectPoints(p, np.zeros(3), np.zeros(3), self.K, self.D)[0].reshape(-1, 2)

    def warp(self, frame, M, size, border=(255, 255, 255)) -> np.ndarray:
        """Obraz po przekształceniu M (idealny -> wynik), próbkowany raz wprost ze zdjęcia."""
        w, h = size
        A = np.asarray(M, float) @ self.K
        B = np.linalg.inv(A)
        if (B @ (w / 2, h / 2, 1))[2] < 0:               # punkty muszą leżeć przed kamerą
            A = -A
        f = cv2.fisheye.initUndistortRectifyMap if self.model == "fisheye" else cv2.initUndistortRectifyMap
        x, y = f(self.K, self.D, A, np.eye(3), (w, h), cv2.CV_32FC1)
        fh, fw = frame.shape[:2]                          # kamera może dziś dawać inną rozdzielczość
        sx, sy = fw / self.size[0], fh / self.size[1]
        if (sx, sy) != (1, 1):
            x, y = (x + .5) * sx - .5, (y + .5) * sy - .5
        return cv2.remap(frame, x.astype(np.float32), y.astype(np.float32), cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=border)

    def view(self) -> np.ndarray:
        """Przekształcenie obrazu idealnego, przy którym cały stół mieści się w kadrze."""
        w, h = self.size
        k = np.linspace(0, 1, 9)
        q = self.ideal([(w * t, h / 2) for t in k] + [(w / 2, h * t) for t in k])
        c = np.array((self.K[0, 2], self.K[1, 2]))
        q = q[np.isfinite(q).all(axis=1)]
        lim = FAR * self.K[0, 0]
        q = np.clip(q, c - lim, c + lim) if len(q) else np.array([[0, 0], [w, h]], float)
        lo, hi = q.min(axis=0), q.max(axis=0)
        s = min(w / max(1.0, hi[0] - lo[0]), h / max(1.0, hi[1] - lo[1]))
        t = np.array((w, h)) / 2 - s * (lo + hi) / 2
        return np.array([[s, 0, t[0]], [0, s, t[1]], [0, 0, 1]])


def find_board(img) -> np.ndarray | None:
    """Narożniki szachownicy na zdjęciu albo None. Szukamy na pomniejszonym, doprecyzowujemy na pełnym."""
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    k = min(1.0, 1280 / max(gray.shape))
    small = cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else gray
    ok, c = cv2.findChessboardCornersSB(small, BOARD, flags=cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_ACCURACY)
    if not ok or c is None or len(c) != BOARD[0] * BOARD[1]:
        return None
    c = c.reshape(-1, 2)
    if k < 1:
        c = (c + .5) / k - .5
        g = c.reshape(BOARD[1], BOARD[0], 2)
        side = min(np.hypot(*np.diff(g, axis=0).reshape(-1, 2).T).min(), np.hypot(*np.diff(g, axis=1).reshape(-1, 2).T).min())
        r = int(np.clip(side * 0.3, 2, 15))
        c = cv2.cornerSubPix(gray, c.astype(np.float32).reshape(-1, 1, 2), (r, r), (-1, -1),
                             (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 40, 0.01)).reshape(-1, 2)
    return c.astype(np.float64)


def is_new(c, shots, size, part=0.05) -> bool:
    """Czy plansza leży wyraźnie inaczej niż na dotychczasowych zdjęciach."""
    far = part * max(size)
    return all(min(np.hypot(*(c - s).T).mean(), np.hypot(*(c - s[::-1]).T).mean()) > far for s in shots)


def coverage(shots, size) -> float:
    """Jaka część kadru leży w obszarze objętym zdjęciami planszy (0-1)."""
    if not len(shots):
        return 0.0
    return float(cv2.contourArea(cv2.convexHull(np.concatenate(shots).astype(np.float32))) / (size[0] * size[1]))


def _whole(lens: Lens) -> bool:
    """Opis jest jednoznaczny na całej szerokości i wysokości kadru oraz w rogach pokrytych do 90 %."""
    w, h = lens.size
    k = np.linspace(.02, .98, 13)
    p = [(w * t, h / 2) for t in k] + [(w / 2, h * t) for t in k]
    p += [(w / 2 + sx * w * .4 * t, h / 2 + sy * h * .4 * t) for t in (.5, .8, 1) for sx in (-1, 1) for sy in (-1, 1)]
    q = lens.ideal(p)
    if not np.isfinite(q).all():
        return False
    return bool((np.diff(q[:13, 0]) > 0).all() and (np.diff(q[13:26, 1]) > 0).all())


def solve(shots, size) -> Lens:
    """Liczy korekcję z narożników szachownicy. ValueError, gdy zdjęcia do tego nie wystarczają."""
    if len(shots) < MIN_SHOTS:
        raise ValueError("shots")
    obj = np.zeros((BOARD[0] * BOARD[1], 1, 3))
    obj[:, 0, :2] = np.mgrid[0:BOARD[0], 0:BOARD[1]].T.reshape(-1, 2)
    img = [_pts(s) for s in shots]
    w, h = size
    crit = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 200, 1e-9)
    out = []
    try:
        rms, K, D, *_ = cv2.calibrateCamera([obj.astype(np.float32)] * len(img), [i.astype(np.float32) for i in img],
                                            (w, h), None, None, criteria=crit)
        out.append(Lens("normal", K, D.ravel(), (w, h), rms))
    except cv2.error:
        pass
    for f in (w / 2, w / 3, w / 1.5):                     # „rybie oko” potrzebuje rozsądnego punktu wyjścia
        K0 = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])
        try:
            rms, K, D, *_ = cv2.fisheye.calibrate(
                [obj.reshape(1, -1, 3)] * len(img), [i.reshape(1, -1, 2) for i in img], (w, h), K0, np.zeros((4, 1)),
                flags=cv2.fisheye.CALIB_RECOMPUTE_EXTRINSIC | cv2.fisheye.CALIB_FIX_SKEW
                | cv2.fisheye.CALIB_USE_INTRINSIC_GUESS, criteria=crit)
        except cv2.error:
            continue
        if np.isfinite(rms) and np.isfinite(K).all() and np.isfinite(D).all():
            out.append(Lens("fisheye", K, D.ravel(), (w, h), rms))
            break
    good = [o for o in out if np.isfinite(o.rms) and 0.1 * w < o.K[0, 0] < 20 * w and _whole(o)]
    if not good:
        raise ValueError("fit")
    return min(good, key=lambda o: o.rms)


def corrected(pts, lens: Lens | None) -> np.ndarray:
    """Punkty zdjęcia w obrazie, do którego odnosi się homografia stołu."""
    return np.asarray(pts, float).reshape(-1, 2) if lens is None else lens.ideal(pts)
