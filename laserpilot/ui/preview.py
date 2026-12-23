"""Podgląd zadania: ścieżki w kolejności wykonywania, animacja, czas, statystyka."""
from __future__ import annotations

import math

import cv2
import numpy as np
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QPen, QColor
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QSlider, QVBoxLayout,
                               QWidget)

from ..i18n import tr
from ..core.planner import Plan, estimate, fmt_time
from . import theme
from .widgets import Combo, button, row


class Timeline:
    """Plan z przypisanym czasem do każdego elementu."""

    def __init__(self, plan: Plan, dev, start):
        self.est = estimate(plan, dev, start)
        self.items = []
        t, pos = 0.0, start
        for o, dt in zip(plan.ops, self.est["per_op"]):
            passes = max(1, o.passes)
            if o.kind == "vector":
                p0 = np.array([pos] + [q[-1] for q in o.polys[:-1]], float)
                p1 = np.array([q[0] for q in o.polys], float)
                rap = np.hypot(*(p1 - p0).T) / dev.rapid_speed
                ln = np.array([float(np.hypot(*np.diff(q, axis=0).T).sum()) for q in o.polys])
                cut = ln / max(0.1, o.cut.speed)
                w = np.empty(2 * len(ln))
                w[0::2], w[1::2] = rap, cut
                c = np.cumsum(w)
                k = dt / passes / c[-1] if c[-1] > 0 else 0
                self.items.append({"op": o, "t": t, "dt": dt / passes, "from": p0, "to": p1,
                                   "tm": t + c[0::2] * k, "te": t + c[1::2] * k, "polys": o.polys})
                pos = tuple(o.polys[-1][-1])
            else:
                n = len(o.rows)
                te = t + dt / passes * (np.arange(n) + 1) / n
                cnt = np.array([len(r.on) for r in o.rows])
                self.items.append({"op": o, "t": t, "dt": dt / passes, "te": te, "rows": n,
                                   "a": np.concatenate([r.e[:-1] for r in o.rows]),
                                   "b": np.concatenate([r.e[1:] for r in o.rows]),
                                   "on": np.concatenate([r.on for r in o.rows]).astype(float),
                                   "c": np.repeat([r.c for r in o.rows], cnt),
                                   "end": np.cumsum(cnt)})
                r = o.rows[-1]
                pos = (float(r.e[-1]), r.c) if o.kind == "hscan" else (r.c, float(r.e[-1]))
            t += dt
        self.total = max(t, 1e-6)

    def head(self, T, start=(0.0, 0.0)):
        """Pozycja głowicy w chwili T."""
        pos = start
        for it in self.items:
            if T < it["t"]:
                break
            if "polys" in it:
                k = int(np.searchsorted(it["te"], T))
                if k >= len(it["te"]):
                    pos = tuple(it["polys"][-1][-1])
                    continue
                if T < it["tm"][k]:
                    t0 = it["te"][k - 1] if k else it["t"]
                    u = (T - t0) / max(1e-9, it["tm"][k] - t0)
                    return tuple(it["from"][k] + (it["to"][k] - it["from"][k]) * u)
                return tuple(_partial(it, k, T)[-1])
            k = min(it["rows"] - 1, int(np.searchsorted(it["te"], T)))
            r = it["op"].rows[k]
            pos = (float(r.e[-1]), r.c) if it["op"].kind == "hscan" else (r.c, float(r.e[-1]))
        return pos


def _partial(it, k, T):
    q = it["polys"][k]
    u = min(1.0, max(0.0, (T - it["tm"][k]) / max(1e-9, it["te"][k] - it["tm"][k])))
    s = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(q, axis=0).T))])
    d = u * s[-1]
    n = max(1, int(np.searchsorted(s, d)))
    end = [np.interp(d, s, q[:, 0]), np.interp(d, s, q[:, 1])]
    return np.vstack([q[:n], [end]])


def render(tl: Timeline, w, h, zoom, px, py, T, rapid=True, shade=False) -> np.ndarray:
    """Obraz BGR podglądu do chwili T."""
    img = np.full((h, w, 3), 255, np.uint8)
    S = 16
    lim = 1 << 25

    def dev(q):
        return np.clip(np.round((q * zoom + [px, py]) * S), -lim, lim).astype(np.int32)

    for it in tl.items:
        if T < it["t"]:
            break
        o = it["op"]
        r, g, b = o.color
        if "polys" in it:
            k = int(np.searchsorted(it["te"], T, side="right"))
            if rapid:
                m = int(np.searchsorted(it["tm"], T, side="right"))
                segs = [dev(np.array([it["from"][i], it["to"][i]])) for i in range(m)]
                if segs:
                    cv2.polylines(img, segs, False, (190, 190, 255), 1, cv2.LINE_AA, 4)
            qs = [dev(q) for q in it["polys"][:k]]
            if k < len(it["polys"]) and T > it["tm"][k]:
                qs.append(dev(_partial(it, k, T)))
            col = (b, g, r)
            if shade:
                v = int(235 - 235 * min(1, o.cut.max_power * o.power_scale / 100))
                col = (v, v, v)
            if qs:
                cv2.polylines(img, qs, False, col, 1, cv2.LINE_AA, 4)
            continue
        k = int(np.searchsorted(it["te"], T, side="right"))
        if not k:
            continue
        n = it["end"][k - 1]
        horiz = o.kind == "hscan"
        L, C = (w, h) if horiz else (h, w)
        oa, oc = (px, py) if horiz else (py, px)
        lo = np.minimum(it["a"][:n], it["b"][:n]) * zoom + oa
        hi = np.maximum(it["a"][:n], it["b"][:n]) * zoom + oa
        band = min(1.0, o.cut.interval * zoom)       # wysokość wiersza w pikselach
        y = it["c"][:n] * zoom + oc - band / 2
        c = np.floor(y).astype(np.int64)
        on = it["on"][:n] / 100
        ok = (on > 0) & (c >= 0) & (c < C) & (hi > 0) & (lo < L)
        if not ok.any():
            continue
        lo, hi, c, on, y = np.clip(lo[ok], 0, L), np.clip(hi[ok], 0, L), c[ok], on[ok], y[ok]
        if not shade and not o.gray:
            on = np.ones_like(on)
        if band < 1:                                 # wiersz może zachodzić na dwa piksele
            nxt = np.clip(y - c + band - 1, 0, band)
            parts = ((c, band - nxt), (c + 1, nxt))
        else:
            parts = ((c, np.ones_like(on)),)
        # pokrycie pikseli: całka odcinka przez różnice na końcach (z ułamkami piksela)
        acc = np.zeros((C + 1, L + 2))
        for x, sg in ((lo, 1.0), (hi, -1.0)):
            i = np.floor(x).astype(np.int64)
            fr = x - i
            for cc, k_ in parts:
                np.add.at(acc, (cc, i), sg * on * k_ * (1 - fr))
                np.add.at(acc, (cc, i + 1), sg * on * k_ * fr)
        cov = np.clip(np.cumsum(acc[:C], axis=1)[:, :L], 0, 1)[..., None]
        if not horiz:
            cov = cov.transpose(1, 0, 2)
        col = np.array((0, 0, 0) if shade else (b, g, r), float)
        img[:] = np.round(img * (1 - cov) + col * cov).astype(np.uint8)
    return img


class PreviewView(QWidget):
    def __init__(self, tl: Timeline, dev, bbox):
        super().__init__()
        self.tl, self.dev = tl, dev
        self.T = tl.total
        self.rapid, self.shade = True, False
        self.zoom, self.pan = 1.0, QPointF(0, 0)
        self.bbox = bbox
        self._fit = True
        self._last = None
        self.setMinimumSize(560, 380)

    def fit(self):
        x0, y0, x1, y1 = self.bbox
        w, h = max(1e-3, x1 - x0), max(1e-3, y1 - y0)
        self.zoom = 0.9 * min(self.width() / w, self.height() / h)
        self.pan = QPointF(self.width() / 2 - (x0 + x1) / 2 * self.zoom,
                           self.height() / 2 - (y0 + y1) / 2 * self.zoom)

    def paintEvent(self, _):
        if self._fit:
            self.fit()
        w, h = self.width(), self.height()
        a = render(self.tl, w, h, self.zoom, self.pan.x(), self.pan.y(), self.T, self.rapid, self.shade)
        im = QImage(a.data, w, h, 3 * w, QImage.Format.Format_BGR888)
        p = QPainter(self)
        p.drawImage(0, 0, im)
        p.setPen(QPen(QColor("#8a94a3"), 1))
        p.drawRect(int(self.pan.x()), int(self.pan.y()), int(self.dev.width * self.zoom),
                   int(self.dev.height * self.zoom))
        if self.T < self.tl.total:
            x, y = self.tl.head(self.T)
            q = QPointF(x * self.zoom + self.pan.x(), y * self.zoom + self.pan.y())
            p.setPen(QPen(QColor("#e00000"), 2))
            p.drawEllipse(q, 6, 6)
        p.end()

    def wheelEvent(self, e):
        k = 1.0015 ** e.angleDelta().y()
        q = e.position()
        x, y = (q.x() - self.pan.x()) / self.zoom, (q.y() - self.pan.y()) / self.zoom
        self._fit = False
        self.zoom = min(2000.0, max(0.02, self.zoom * k))
        self.pan = QPointF(q.x() - x * self.zoom, q.y() - y * self.zoom)
        self.update()

    def mousePressEvent(self, e):
        self._last = e.position()

    def mouseMoveEvent(self, e):
        if e.buttons():
            self._fit = False
            self.pan += e.position() - self._last
            self._last = e.position()
            self.update()

    def mouseDoubleClickEvent(self, _):
        self._fit = True
        self.update()


class PreviewDialog(QDialog):
    def __init__(self, win, plan: Plan, dev, start):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr("Podgląd"))
        self.resize(980, 700)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.tl = Timeline(plan, dev, start)
        v = QVBoxLayout(self)
        self.view = PreviewView(self.tl, dev, plan.bbox())
        v.addWidget(self.view, 1)
        self.sl = QSlider(Qt.Orientation.Horizontal)
        self.sl.setRange(0, 2000)
        self.sl.setValue(2000)
        self.sl.valueChanged.connect(self._slide)
        self.play = button(tr("Odtwórz"), "start", self.toggle)
        self.spd = Combo({1: "×1", 5: "×5", 20: "×20", 100: "×100"}, 20)
        self.lab = QLabel()
        self.lab.setMinimumWidth(110)
        r = QHBoxLayout()
        for w in (self.play, self.spd):
            r.addWidget(w)
        r.addWidget(self.sl, 1)
        r.addWidget(self.lab)
        v.addLayout(r)
        e = self.tl.est
        cr, cs = QCheckBox(tr("Pokaż przejazdy")), QCheckBox(tr("Cieniuj według mocy"))
        cr.setChecked(True)
        cr.toggled.connect(lambda x: (setattr(self.view, "rapid", x), self.view.update()))
        cs.toggled.connect(lambda x: (setattr(self.view, "shade", x), self.view.update()))
        v.addWidget(row(cr, cs, button(tr("Zapisz obraz..."), fn=self.save), stretch=True))
        parts = "   ".join(f"{o.name}: {fmt_time(t)}" for o, t in list(zip(plan.ops, e["per_op"]))[:12])
        s = QLabel(tr("<b>Szacowany czas: {a}</b>  |  cięcie {b:.2f} m, przejazdy {c:.2f} "
                      "m<br>{parts}", a=fmt_time(e['time']), b=e['cut'] / 1000, c=e['rapid'] / 1000, parts=parts))
        s.setWordWrap(True)
        v.addWidget(s)
        if plan.warnings:
            wl = QLabel("⚠ " + "<br>⚠ ".join(plan.warnings))
            wl.setStyleSheet(f"color:{theme.cur['warn']}")
            wl.setWordWrap(True)
            v.addWidget(wl)
        self.tm = QTimer(self)
        self.tm.setInterval(40)
        self.tm.timeout.connect(self._tick)
        self._slide(2000)

    def _slide(self, x):
        self.view.T = self.tl.total * x / 2000
        self.lab.setText(f"{fmt_time(self.view.T)} / {fmt_time(self.tl.total)}")
        self.view.update()

    def toggle(self):
        if self.tm.isActive():
            self.tm.stop()
            self.play.setText(tr("Odtwórz"))
            return
        if self.view.T >= self.tl.total:
            self.view.T = 0.0
        self.play.setText(tr("Zatrzymaj"))
        self.tm.start()

    def _tick(self):
        self.view.T = min(self.tl.total, self.view.T + 0.04 * self.spd.key())
        self.sl.blockSignals(True)
        self.sl.setValue(int(2000 * self.view.T / self.tl.total))
        self.sl.blockSignals(False)
        self.lab.setText(f"{fmt_time(self.view.T)} / {fmt_time(self.tl.total)}")
        self.view.update()
        if self.view.T >= self.tl.total:
            self.toggle()

    def save(self):
        from PySide6.QtWidgets import QFileDialog
        fn, _ = QFileDialog.getSaveFileName(self, tr("Zapisz podgląd"), "podglad.png", "PNG (*.png)")
        if fn:
            self.view.grab().save(fn)


def hull(points: np.ndarray) -> np.ndarray:
    h = cv2.convexHull(points.astype(np.float32).reshape(-1, 1, 2))[:, 0, :].astype(float)
    if len(h) > 200:                       # objazd ma być płynny, nie z tysiącem przystanków
        eps = 0.0005 * math.hypot(*(h.max(0) - h.min(0)))
        h = cv2.approxPolyDP(h.astype(np.float32).reshape(-1, 1, 2), eps, True)[:, 0, :].astype(float)
    return np.vstack([h, h[:1]])
