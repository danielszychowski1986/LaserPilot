"""Symulowana kamera na głowicy: wirtualny wydruk na stole do nauki i testów bez maszyny."""
from __future__ import annotations

import math

import cv2
import numpy as np

from . import geometry as g
from .vision import HeadCam


def true_cam(w=1280, h=720, mm=0.05, angle=2.3, dx=38.4, dy=-21.7) -> HeadCam:
    """Parametry „prawdziwej” kamery, których program nie zna i musi je zmierzyć."""
    c, s = math.cos(math.radians(angle)) * mm, math.sin(math.radians(angle)) * mm
    return HeadCam((c, -s, s, c), (w, h), dx, dy)


class SimCamera:
    def __init__(self, cam: HeadCam | None = None, noise=4.0, blur=1.2, lens=0.03, seed=3):
        self.cam = cam or true_cam()
        self.noise, self.blur, self.lens = noise, blur, lens
        self.rng = np.random.default_rng(seed)
        self.items: list[tuple[list, bool, float, int]] = []     # (wielokąty mm, wypełnione, grubość mm, szarość)
        self.burn = lambda: []                                   # odcinki wypalone przez symulator [mm]
        self.paper: np.ndarray | None = None
        w, h = self.cam.size
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        x, y = (xx - w / 2) / (w / 2), (yy - h / 2) / (w / 2)
        r2 = x * x + y * y
        self._light = (0.78 + 0.2 * (1 - r2) + 0.06 * x)[..., None].clip(0.2, 1.1)
        k = 1 + lens * r2
        self._map = ((x * k) * w / 2 + w / 2, (y * k) * w / 2 + h / 2)

    def add(self, polys, fill=False, width=0.2, gray=25) -> None:
        self.items.append(([np.asarray(p, float) for p in polys], fill, width, gray))

    def lay_sheet(self, shapes, marks, tf, margin=15.0, ring=False) -> None:
        """Kładzie wydruk projektu: znaczniki czarne, reszta cienką linią. tf: projekt -> stół."""
        self.items, allp = [], []
        ids = {id(s) for s in marks}
        for top in shapes:
            for s, m in top.leaves():
                if s.kind == "image":
                    continue
                pol = [np.asarray(tf(a)) for a, _ in g.flatten(s.path(), m, 0.02)]
                if not pol:
                    continue
                allp += pol
                closed = all(np.hypot(*(a[0] - a[-1])) < 1e-3 for a in pol)
                on = id(s) in ids
                self.add(pol, on and closed and not ring, 0.9 if on else 0.25, 25 if on else 110)
        if allp:
            q = np.vstack(allp)
            r = cv2.minAreaRect(q.astype(np.float32))
            self.paper = cv2.boxPoints((r[0], (r[1][0] + 2 * margin, r[1][1] + 2 * margin), r[2]))

    def grab(self, head) -> np.ndarray:
        w, h = self.cam.size
        M = np.linalg.inv(self.cam.matrix(w))
        org = np.array([head[0] + self.cam.dx, head[1] + self.cam.dy])
        c = np.array([(w - 1) / 2, (h - 1) / 2])
        px = 1 / self.cam.scale(w)

        def T(p):
            return np.round(((p - org) @ M.T + c) * 16).astype(np.int32)
        a = np.full((h, w, 3), (92, 104, 112), np.uint8)
        if self.paper is not None:
            cv2.fillPoly(a, [T(self.paper)], (236, 240, 242), cv2.LINE_AA, 4)
        else:
            a[:] = (236, 240, 242)
        lim = max(w, h) * px ** -1 * 1.2
        for pol, fill, wd, gray in self.items:
            near = [p for p in pol if (np.abs(p - org).min(0) < lim).all()
                    or (p.min(0) < org + lim).all() and (p.max(0) > org - lim).all()]
            if not near:
                continue
            q = [T(p) for p in near]
            if fill:
                cv2.fillPoly(a, q, (gray,) * 3, cv2.LINE_AA, 4)
            else:
                cv2.polylines(a, q, False, (gray,) * 3, max(1, round(wd * px)), cv2.LINE_AA, 4)
        q = np.asarray(self.burn(), float).reshape(-1, 4)
        if len(q):
            lo, hi = np.minimum(q[:, :2], q[:, 2:]), np.maximum(q[:, :2], q[:, 2:])
            q = q[((lo < org + lim) & (hi > org - lim)).all(1)]
            cv2.polylines(a, [T(s.reshape(2, 2)) for s in q], False, (18, 30, 48), max(2, round(0.25 * px)),
                          cv2.LINE_AA, 4)
        f = cv2.remap(a, *(m.astype(np.float32) for m in self._map), cv2.INTER_LINEAR,
                      borderMode=cv2.BORDER_REPLICATE)
        f = cv2.GaussianBlur(f, (0, 0), self.blur).astype(np.float32) * self._light
        f += self.rng.normal(0, self.noise, f.shape[:2]).astype(np.float32)[..., None]
        return np.clip(f, 0, 255).astype(np.uint8)
