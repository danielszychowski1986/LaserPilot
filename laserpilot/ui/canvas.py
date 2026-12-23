"""Obszar roboczy: rysowanie, zaznaczanie, przekształcanie, edycja węzłów, przyciąganie."""
from __future__ import annotations

import io
import math

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QImage, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF, QTransform)
from PySide6.QtWidgets import QMenu, QWidget

from ..i18n import tr
from ..core import geometry as g
from ..core.model import MARKS, Document, Shape, layer_color
from ..core.ops import output_shapes
from . import theme

HANDLE = 9          # rozmiar uchwytu w pikselach
MAX_STARTS = 400    # przy większej liczbie konturów znaczniki startu tylko by przeszkadzały


def to_qpath(path) -> QPainterPath:
    q = QPainterPath()
    for closed, st, segs in path:
        q.moveTo(*st)
        for s in segs:
            q.lineTo(*s) if len(s) == 2 else q.cubicTo(*s)
        if closed:
            q.closeSubpath()
    return q


def _bend_segment(a, seg, b, delta, t=0.5):
    """Przeciągnięcie środka odcinka zamienia go w krzywą / wygina krzywą."""
    if len(seg) == 2:
        c1 = (a[0] + (b[0] - a[0]) / 3, a[1] + (b[1] - a[1]) / 3)
        c2 = (a[0] + (b[0] - a[0]) * 2 / 3, a[1] + (b[1] - a[1]) * 2 / 3)
    else:
        c1, c2 = seg[:2], seg[2:4]
    k = 4 / 3
    return (c1[0] + delta[0] * k, c1[1] + delta[1] * k, c2[0] + delta[0] * k,
            c2[1] + delta[1] * k, b[0], b[1])


class Canvas(QWidget):
    changed = Signal()                  # zmieniono dokument
    selection_changed = Signal()
    cursor_moved = Signal(float, float)
    tool_changed = Signal(str)
    laser_goto = Signal(float, float)
    hint = Signal(str)
    text_edit = Signal(object, float, float)     # (kształt lub None, x, y)
    files_dropped = Signal(list)
    point_picked = Signal(float, float)

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.doc = Document()
        self.sel: list[Shape] = []
        self.tool = "select"
        self.cur_layer = 0
        self.zoom = 1.0
        self.pan = QPointF(20, 20)
        self.filled = False
        self.grid = 10.0
        self.snap_grid = True
        self.snap_obj = True
        self.laser_pos: tuple[float, float] | None = None
        self.camera: QPixmap | None = None
        self.camera_rect: QRectF | None = None
        self.marks: list = []            # znaczniki druku do ponumerowania [(x, y)]
        self.draw_opts = {"radius": 0.0, "sides": 6, "star": 0.0}
        self._cache: dict[int, tuple] = {}
        self._flat: dict[int, tuple] = {}
        self._pix: dict[int, QPixmap] = {}
        self._drag = None
        self._poly: list = []
        self._node_sel: tuple | None = None
        self._cur = (0.0, 0.0)
        self._snap_pts: list | None = None
        self._snap_mark = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self.setMinimumSize(300, 240)

    # ------------------------------------------------------------ widok
    def T(self) -> QTransform:
        return QTransform(self.zoom, 0, 0, self.zoom, self.pan.x(), self.pan.y())

    def to_doc(self, p) -> tuple[float, float]:
        return (p.x() - self.pan.x()) / self.zoom, (p.y() - self.pan.y()) / self.zoom

    def fit(self, rect=None) -> None:
        d = self.settings.device
        x0, y0, x1, y1 = rect or (0, 0, d.width, d.height)
        w, h = max(1e-3, x1 - x0), max(1e-3, y1 - y0)
        self.zoom = max(0.02, min(400.0, 0.92 * min(self.width() / w, self.height() / h)))
        self.pan = QPointF(self.width() / 2 - (x0 + x1) / 2 * self.zoom,
                           self.height() / 2 - (y0 + y1) / 2 * self.zoom)
        self.update()

    def fit_selection(self) -> None:
        self.fit(self.fast_bbox(self.sel or self.doc.shapes))

    def wheelEvent(self, e):
        k = 1.0015 ** e.angleDelta().y()
        z = max(0.02, min(400.0, self.zoom * k))
        p = e.position()
        x, y = self.to_doc(p)
        self.zoom = z
        self.pan = QPointF(p.x() - x * z, p.y() - y * z)
        self.update()

    # ------------------------------------------------------------ dokument
    def set_doc(self, doc: Document) -> None:
        self.doc = doc
        self.sel = []
        self._node_sel = None
        self._poly = []
        self._pix.clear()
        self.doc_changed()
        self.selection_changed.emit()

    def doc_changed(self) -> None:
        self._cache.clear()
        self._flat.clear()
        self._snap_pts = None
        self.update()
        self.changed.emit()

    def set_selection(self, shapes) -> None:
        self.sel = [s for s in shapes if s in self.doc.shapes]
        self._node_sel = None
        self.update()
        self.selection_changed.emit()

    def reselect_by_index(self, idx) -> None:
        self.set_selection([self.doc.shapes[i] for i in idx if i < len(self.doc.shapes)])

    def set_tool(self, t: str) -> None:
        self._finish_poly(False)
        self.tool = t
        self._node_sel = None
        self.setCursor(QCursor(Qt.CursorShape.ArrowCursor if t in ("select", "node")
                               else Qt.CursorShape.CrossCursor))
        self.hint.emit({
            "select": tr("Kliknij, aby zaznaczyć. Shift dodaje. Ctrl przy skalowaniu = od środka."),
            "node": tr("Przeciągaj węzły. Dwuklik na odcinku dodaje węzeł, Delete usuwa. "
                    "Przeciągnięcie odcinka wygina go. L = linia prosta, B = rozetnij, S = wygładź."),
            "tabs": tr("Kliknij linię, aby dodać mostek. Mostek i zielony początek cięcia możesz przeciągnąć. "
                       "Klik w mostek usuwa go, dwuklik w początek przywraca wybór programu."),
            "line": tr("Klikaj kolejne punkty. Dwuklik lub Enter kończy, klik w początek zamyka."),
            "rect": tr("Przeciągnij. Shift = kwadrat, Ctrl = od środka."),
            "ellipse": tr("Przeciągnij. Shift = okrąg, Ctrl = od środka."),
            "polygon": tr("Przeciągnij od środka na zewnątrz."),
            "text": tr("Kliknij miejsce, w którym ma być tekst."),
            "measure": tr("Przeciągnij, aby zmierzyć odległość."),
            "laser": tr("Kliknij, a głowica podjedzie w to miejsce (laser wyłączony)."),
            "pick": tr("Wskaż punkt na projekcie."),
        }.get(t, ""))
        self.tool_changed.emit(t)
        self.update()

    def _qpath(self, s: Shape, m) -> QPainterPath:
        k = id(s)
        c = self._cache.get(k)
        if c is None or c[0] is not s:
            c = (s, to_qpath(s.path()))
            self._cache[k] = c
        return QTransform(*m).map(c[1])

    def fast_bbox(self, shapes):
        """Prostokąt otaczający liczony przez Qt (szybszy niż Shape.bbox przy rysowaniu)."""
        r = None
        for sh in shapes:
            for s, m in sh.leaves():
                b = self._qpath(s, m).boundingRect()
                if s.path():
                    r = b if r is None else _unite(r, b)
        return (r.left(), r.top(), r.right(), r.bottom()) if r is not None else None

    def _pixmap(self, s: Shape) -> QPixmap:
        k = hash((id(s.p["png"]), s.p.get("brightness"), s.p.get("contrast"), s.p.get("gamma"),
                  s.p.get("invert")))
        pm = self._pix.get(k)
        if pm is None:
            from ..core.raster import adjust, open_gray
            im = adjust(open_gray(s.p["png"]), s.p)
            im.thumbnail((3000, 3000))
            b = io.BytesIO()
            im.save(b, "BMP")
            pm = QPixmap.fromImage(QImage.fromData(b.getvalue()))
            if len(self._pix) > 60:
                self._pix.clear()
            self._pix[k] = pm
        return pm

    # ------------------------------------------------------------ rysowanie
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.cur["canvas"]))
        d = self.settings.device
        T = self.T()
        p.setTransform(T)
        p.fillRect(QRectF(0, 0, d.width, d.height), QColor("white"))
        if self.camera is not None:
            p.setOpacity(0.75)
            p.drawPixmap(self.camera_rect or QRectF(0, 0, d.width, d.height), self.camera,
                         QRectF(self.camera.rect()))
            p.setOpacity(1)
        self._grid(p, d)
        selset = set(map(id, self.sel))
        vis = QRectF(*self.to_doc(QPointF(0, 0)), self.width() / self.zoom, self.height() / self.zoom)
        for top in self.doc.shapes:
            chosen = id(top) in selset
            for s, m in top.leaves():
                la = self.doc.layers.get(s.layer)
                if la is not None and not la.show:
                    continue
                self._shape(p, s, m, chosen, vis)
        p.resetTransform()
        self._overlay(p, T)
        self._rulers(p, d)
        p.end()

    def _shape(self, p, s, m, chosen, vis):
        c = QColor(layer_color(s.layer))
        if s.kind == "image":
            p.save()
            p.setTransform(QTransform(*m), True)
            w, h = s.p["w"], s.p["h"]
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            pm = self._pixmap(s)
            p.setOpacity(0.9)
            p.drawPixmap(QRectF(-w / 2, -h / 2, w, h), pm, QRectF(pm.rect()))
            p.restore()
        q = self._qpath(s, m)
        if not q.controlPointRect().adjusted(-1, -1, 1, 1).intersects(vis):
            return
        pen = QPen(c, 1.6 if chosen else 1.1)
        pen.setCosmetic(True)
        if chosen:
            pen.setStyle(Qt.PenStyle.DashLine)
        la = self.doc.layers.get(s.layer)
        fill = la is not None and any(k.mode in ("fill", "offset", "image") for k in la.cuts)
        if fill and s.kind != "image":
            f = QColor(c)
            f.setAlpha(210 if self.filled else 45)
            p.setBrush(QBrush(f))
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawPath(q)

    def _grid(self, p, d):
        step = self.grid
        while step * self.zoom < 7:
            step *= 5 if round(step / self.grid) % 10 else 2
        pen = QPen(QColor("#e4e7eb"), 1)
        pen.setCosmetic(True)
        big = QPen(QColor("#cbd1d8"), 1)
        big.setCosmetic(True)
        for size, other, vert in ((d.width, d.height, True), (d.height, d.width, False)):
            for i in range(int(size / step) + 1):
                v = i * step
                # linie główne liczone od zera maszyny
                if vert and d.origin_right:
                    v = d.width - v
                if not vert and d.origin_front:
                    v = d.height - v
                p.setPen(big if i % 5 == 0 else pen)
                p.drawLine(QPointF(v, 0) if vert else QPointF(0, v),
                           QPointF(v, other) if vert else QPointF(other, v))
        pen = QPen(QColor("#5b6572"), 1.5)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(0, 0, d.width, d.height))

    def _rulers(self, p, d):
        p.setPen(QColor(theme.cur["text"]))
        p.setFont(QFont("Segoe UI", 7))
        step = 1.0
        for step in (0.1, 0.5, 1, 5, 10, 20, 50, 100, 200, 500):
            if step * self.zoom >= 45:
                break
        p.fillRect(0, 0, self.width(), 16, QColor(theme.cur["bar"]))
        p.fillRect(0, 0, 34, self.height(), QColor(theme.cur["bar"]))
        for i in range(int(d.width / step) + 1):
            x = d.width - i * step if d.origin_right else i * step
            X = x * self.zoom + self.pan.x()
            if 34 < X < self.width():
                p.drawLine(int(X), 11, int(X), 16)
                p.drawText(int(X) + 2, 11, f"{i * step:g}")
        for i in range(int(d.height / step) + 1):
            y = d.height - i * step if d.origin_front else i * step
            Y = y * self.zoom + self.pan.y()
            if 16 < Y < self.height():
                p.drawLine(29, int(Y), 34, int(Y))
                p.drawText(2, int(Y) + 9, f"{i * step:g}")

    def handles(self):
        """Uchwyty zaznaczenia: nazwa -> punkt w dokumencie."""
        b = self.fast_bbox(self.sel)
        if not b:
            return {}, None
        x0, y0, x1, y1 = b
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        return {"nw": (x0, y0), "n": (cx, y0), "ne": (x1, y0), "e": (x1, cy), "se": (x1, y1),
                "s": (cx, y1), "sw": (x0, y1), "w": (x0, cy),
                "rot": (cx, y0 - 26 / self.zoom)}, b

    def _overlay(self, p, T):
        d = self.settings.device
        ox, oy = d.from_machine(0, 0)
        o = T.map(QPointF(ox, oy))
        p.setPen(QPen(QColor("#d62828"), 2))
        sx, sy = (-1 if d.origin_right else 1), (-1 if d.origin_front else 1)
        p.drawLine(o, o + QPointF(22 * sx, 0))
        p.setPen(QPen(QColor("#2a9d3a"), 2))
        p.drawLine(o, o + QPointF(0, 22 * sy))
        # początek zadania
        if self.doc.start_from != "absolute" and (b := self.fast_bbox(output_shapes(self.doc))):
            c, r = self.doc.job_origin
            q = T.map(QPointF(b[0] + (b[2] - b[0]) * c / 2, b[1] + (b[3] - b[1]) * r / 2))
            p.setPen(QPen(QColor("#0a8f3c"), 2))
            p.setBrush(QColor(10, 143, 60, 90))
            p.drawRect(QRectF(q.x() - 5, q.y() - 5, 10, 10))
        for i, (x, y) in enumerate(self.marks):
            q = T.map(QPointF(x, y))
            p.setPen(QPen(QColor("#b5179e"), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = max(9.0, self.settings.device.mark_size * self.zoom * 0.7)
            p.drawEllipse(q, r, r)
            p.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            p.drawText(q + QPointF(r + 2, -r + 4), str(i + 1))
        if self.laser_pos:
            q = T.map(QPointF(*self.laser_pos))
            p.setPen(QPen(QColor("#e00000"), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(q, 7, 7)
            p.drawLine(q - QPointF(12, 0), q + QPointF(12, 0))
            p.drawLine(q - QPointF(0, 12), q + QPointF(0, 12))
        if self.tool == "select" and self.sel:
            hs, b = self.handles()
            if b:
                r = QRectF(T.map(QPointF(b[0], b[1])), T.map(QPointF(b[2], b[3])))
                p.setPen(QPen(QColor("#2f6fde"), 1, Qt.PenStyle.DotLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(r)
                p.setPen(QPen(QColor("#2f6fde"), 1.3))
                p.setBrush(QColor("white"))
                locked = any(s.locked for s in self.sel)
                for n, pt in hs.items():
                    q = T.map(QPointF(*pt))
                    if locked:
                        continue
                    if n == "rot":
                        p.drawEllipse(q, 5, 5)
                    else:
                        p.drawRect(QRectF(q.x() - HANDLE / 2, q.y() - HANDLE / 2, HANDLE, HANDLE))
        if self.tool == "node":
            self._draw_nodes(p, T)
        self._draw_marks(p, T)
        dr = self._drag
        if dr and dr["mode"] == "band":
            a, b = T.map(QPointF(*dr["start"])), T.map(QPointF(*self._cur))
            right = self._cur[0] >= dr["start"][0]
            c = QColor("#d64545") if right else QColor("#2a9d3a")
            p.setPen(QPen(c, 1, Qt.PenStyle.DashLine))
            c.setAlpha(30)
            p.setBrush(c)
            p.drawRect(QRectF(a, b).normalized())
        if dr and dr["mode"] == "draw" and dr.get("shape"):
            s = dr["shape"]
            p.setPen(QPen(QColor(layer_color(s.layer)), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(T.map(QTransform(*s.m).map(to_qpath(s.path()))))
            b = s.bbox()
            self._tip(p, T.map(QPointF(*self._cur)), f"{b[2] - b[0]:.2f} × {b[3] - b[1]:.2f} mm")
        if dr and dr["mode"] == "measure":
            a, b = dr["start"], self._cur
            p.setPen(QPen(QColor("#b5179e"), 1.5))
            p.drawLine(T.map(QPointF(*a)), T.map(QPointF(*b)))
            dx, dy = b[0] - a[0], b[1] - a[1]
            self._tip(p, T.map(QPointF(*b)), f"{math.hypot(dx, dy):.2f} mm  (X {abs(dx):.2f}, "
                      f"Y {abs(dy):.2f}, {math.degrees(math.atan2(-dy, dx)):.1f}°)")
        if self._poly:
            p.setPen(QPen(QColor(layer_color(self.cur_layer)), 1.5))
            pts = [T.map(QPointF(*q)) for q in self._poly + [self._cur]]
            p.drawPolyline(QPolygonF(pts))
            p.setBrush(QColor("white"))
            p.drawEllipse(pts[0], 4, 4)
            a, b = self._poly[-1], self._cur
            self._tip(p, pts[-1], f"{math.dist(a, b):.2f} mm")
        if self._snap_mark:
            q = T.map(QPointF(*self._snap_mark))
            p.setPen(QPen(QColor("#e07b00"), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(q, 7, 7)

    def _tip(self, p, at, text):
        p.setFont(QFont("Segoe UI", 9))
        w = p.fontMetrics().horizontalAdvance(text) + 12
        r = QRectF(at.x() + 14, at.y() + 12, w, 20)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(30, 36, 44, 220))
        p.drawRoundedRect(r, 4, 4)
        p.setPen(QColor("white"))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    # ------------------------------------------------------------ węzły
    def _node_shape(self) -> Shape | None:
        return self.sel[0] if len(self.sel) == 1 and self.sel[0].kind not in ("group", "image", "text") \
            else None

    def _draw_nodes(self, p, T):
        s = self._node_shape()
        if not s:
            return
        M = QTransform(*s.m) * T
        for i, (closed, st, segs) in enumerate(s.path()):
            prev = st
            for j, sg in enumerate(segs):
                if len(sg) == 6:
                    p.setPen(QPen(QColor("#8aa4cf"), 1))
                    a, c1 = M.map(QPointF(*prev)), M.map(QPointF(sg[0], sg[1]))
                    c2, b = M.map(QPointF(sg[2], sg[3])), M.map(QPointF(sg[4], sg[5]))
                    p.drawLine(a, c1)
                    p.drawLine(b, c2)
                    p.setBrush(QColor("#8aa4cf"))
                    p.drawEllipse(c1, 3, 3)
                    p.drawEllipse(c2, 3, 3)
                prev = sg[-2:]
            for j in range(len(segs) + 1):
                q = M.map(QPointF(*(st if j == 0 else segs[j - 1][-2:])))
                on = self._node_sel == (i, j)
                p.setPen(QPen(QColor("#2f6fde"), 1.3))
                p.setBrush(QColor("#2f6fde") if on else QColor("#7ee081") if j == 0 else QColor("white"))
                p.drawRect(QRectF(q.x() - 4, q.y() - 4, 8, 8))

    def _hit_node(self, pos):
        """('node', i, j) | ('ctrl', i, j, 0/1) | ('seg', i, j) - indeks segmentu."""
        s = self._node_shape()
        if not s:
            return None
        M = QTransform(*s.m) * self.T()
        best, bd = None, 9.0
        path = s.path()

        def test(pt, tag, bias=0.0):
            nonlocal best, bd
            q = M.map(QPointF(*pt))
            d = math.hypot(q.x() - pos.x(), q.y() - pos.y()) + bias
            if d < bd:
                best, bd = tag, d
        for i, (closed, st, segs) in enumerate(path):
            for j in range(len(segs) + 1):
                test(st if j == 0 else segs[j - 1][-2:], ("node", i, j))
            for j, sg in enumerate(segs):
                if len(sg) == 6:
                    test(sg[:2], ("ctrl", i, j, 0), 0.5)
                    test(sg[2:4], ("ctrl", i, j, 1), 0.5)
        if best:
            return best
        for i, (closed, st, segs) in enumerate(path):
            prev = st
            for j, sg in enumerate(list(segs) + ([st] if closed else [])):
                for k in range(1, 20):
                    test(_at(prev, sg, k / 20), ("seg", i, j, k / 20), 2.0)
                prev = sg[-2:]
        return best

    def _edit_path(self, fn, checkpoint=True):
        s = self._node_shape()
        if not s:
            return
        if checkpoint:
            self.doc.checkpoint()
        path = [[c, st, list(sg)] for c, st, sg in s.path()]
        fn(path)
        path = tuple((c, tuple(st), tuple(tuple(q) for q in sg)) for c, st, sg in path if sg)
        s.kind = "path"
        s.p = {"path": path, **{k: s.p[k] for k in MARKS if k in s.p}}
        s._cache = None
        if not path:
            self.doc.shapes.remove(s)
            self.set_selection([])
        self.doc_changed()

    def _node_drag(self, dr):
        s = self._node_shape()
        inv = g.inv(s.m)
        p = g.apply(inv, *self._cur)
        q = g.apply(inv, *dr["start"])
        dx, dy = p[0] - q[0], p[1] - q[1]
        t = dr["hit"]

        def fn(path):
            path[:] = [[c, st, list(sg)] for c, st, sg in dr["orig"]]
            c, st, segs = path[t[1]]
            j = t[2]
            if t[0] == "node":
                n = len(segs)
                if j == 0:
                    path[t[1]][1] = (st[0] + dx, st[1] + dy)
                    if c and len(segs[-1]) == 6 and math.dist(segs[-1][-2:], st) < 1e-6:
                        z = segs[-1]
                        segs[-1] = (z[0], z[1], z[2] + dx, z[3] + dy, z[4] + dx, z[5] + dy)
                else:
                    z = segs[j - 1]
                    segs[j - 1] = (z[0] + dx, z[1] + dy) if len(z) == 2 else \
                        (z[0], z[1], z[2] + dx, z[3] + dy, z[4] + dx, z[5] + dy)
                if j < n and len(segs[j]) == 6:
                    z = segs[j]
                    segs[j] = (z[0] + dx, z[1] + dy) + tuple(z[2:])
            elif t[0] == "ctrl":
                z = list(segs[j])
                z[t[3] * 2] += dx
                z[t[3] * 2 + 1] += dy
                segs[j] = tuple(z)
            elif t[0] == "seg":
                a = st if j == 0 else segs[j - 1][-2:]
                if j == len(segs):
                    segs.append(tuple(st))
                segs[j] = _bend_segment(a, segs[j], segs[j][-2:], (dx, dy))
        self._edit_path(fn, False)

    # ------------------------------------------------------------ mostki i początek cięcia
    def _line_leaves(self, shapes=None):
        """(kształt główny, element, macierz) dla widocznych linii."""
        for top in self.doc.shapes if shapes is None else shapes:
            for s, m in top.leaves():
                la = self.doc.layers.get(s.layer)
                if s.kind != "image" and not top.locked and (la is None or la.show):
                    yield top, s, m

    def contours(self, s, m) -> list[np.ndarray]:
        """Kontury elementu w dokumencie (zapamiętane, dopóki się nie zmienią)."""
        c = self._flat.get(id(s))
        geo = {k: v for k, v in s.p.items() if k not in MARKS}
        if c is None or c[0] is not s or c[1] != m or c[2] != geo:
            c = (s, m, geo, [a for a, _ in g.flatten(s.path(), m, 0.05) if len(a) > 1])
            self._flat[id(s)] = c
        return c[3]

    def mark_items(self):
        """Mostki i początki do pokazania: (rodzaj, top, s, m, nr, kontur, punkt, kierunek, ręczny)."""
        for top, s, m in self._line_leaves():
            for i, q in enumerate(s.p.get("tabs", ())):
                yield "tab", top, s, m, i, *self._on_contour(s, m, q), True
        if self.tool != "tabs":
            return
        n = 0
        for top, s, m in self._line_leaves(self.sel):
            own = {}
            for i, q in enumerate(s.p.get("start", ())):
                k, pt, u = self._on_contour(s, m, q)
                own[k] = i, pt, u
            for k, a in enumerate(self.contours(s, m)):
                if (n := n + 1) > MAX_STARTS:
                    return
                i, pt, u = own.get(k) or (-1, tuple(a[0]), _unit(a[1] - a[0]))
                yield "start", top, s, m, i, k, pt, u, k in own

    def _on_contour(self, s, m, local):
        x, y = g.apply(m, *local)
        cs = self.contours(s, m)
        if not cs:
            return 0, (x, y), (1.0, 0.0)
        k, (_, _, i, pt) = min(((k, g.nearest_on(a, x, y)) for k, a in enumerate(cs)), key=lambda t: t[1][0])
        return k, pt, _unit(cs[k][i + 1] - cs[k][i])

    def _draw_marks(self, p, T):
        for kind, _, s, _, _, _, pt, (ux, uy), manual in self.mark_items():
            q = T.map(QPointF(*pt))
            if not self.rect().adjusted(-20, -20, 20, 20).contains(q.toPoint()):
                continue
            if kind == "tab":
                la = self.doc.layers.get(s.layer)
                r = max(4.0, (la.cuts[0].tab_size if la else 0.5) * self.zoom / 2)
                a, b = q - QPointF(ux * r, uy * r), q + QPointF(ux * r, uy * r)
                for col, w in (("white", 7), ("#ff7a00", 4)):
                    p.setPen(QPen(QColor(col), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
                    p.drawLine(a, b)
                continue
            p.setPen(QPen(QColor("#12813a"), 1.4))
            p.setBrush(QColor("#2fbf5b") if manual else QColor("white"))
            p.drawPolygon(QPolygonF([q + QPointF(ux * a - uy * b, uy * a + ux * b)
                                     for a, b in ((10, 0), (-5, 6), (-5, -6))]))

    def _hit_mark(self, pos):
        best, bd = None, 10.0
        for it in self.mark_items():
            q = self.T().map(QPointF(*it[6]))
            d = math.hypot(q.x() - pos.x(), q.y() - pos.y()) - (1 if it[0] == "tab" else 0)
            if d < bd:
                best, bd = it, d
        return best

    def _press_mark(self, pos):
        it = self._hit_mark(pos)
        if it:
            kind, top, s, m, i, k = it[:6]
            self._drag = {"mode": "mark", "kind": kind, "s": s, "m": m, "i": i, "k": k, "start": self.to_doc(pos),
                          "moved": False, "new": False}
            return
        x, y = self.to_doc(pos)
        best = None
        for top, s, m in self._line_leaves():
            r = self._qpath(s, m).controlPointRect().adjusted(-8 / self.zoom, -8 / self.zoom, 8 / self.zoom, 8 / self.zoom)
            for a in self.contours(s, m) if r.contains(QPointF(x, y)) else ():
                d = g.nearest_on(a, x, y)[0] - (1e-6 if top in self.sel else 0)
                if d * self.zoom < 8 and (best is None or d < best[0]):
                    best = d, top, s, m
        if best is None:
            s = self.hit(pos)
            self.set_selection([s] if s else [])
            return
        _, top, s, m = best
        self.doc.checkpoint()
        self._drag = {"mode": "mark", "kind": "tab", "s": s, "m": m, "i": len(s.p.get("tabs", ())), "k": None,
                      "start": (x, y), "moved": True, "new": True}
        self._move_mark(self._drag, x, y)
        if top not in self.sel:
            self.set_selection([top])
        la = self.doc.layers.get(s.layer)
        if la and not any(c.mode == "line" for c in la.cuts):
            self.hint.emit(tr("Mostki działają tylko na warstwach w trybie Linia."))

    def _move_mark(self, dr, x, y):
        s, m = dr["s"], dr["m"]
        cs = self.contours(s, m)
        if dr["kind"] == "start":                        # początek zostaje na swoim konturze
            cs = cs[dr["k"]:dr["k"] + 1]
        if not cs:
            return
        pt = min((g.nearest_on(a, x, y) for a in cs), key=lambda t: t[0])[3]
        key = "tabs" if dr["kind"] == "tab" else "start"
        pts = list(s.p.get(key, ()))
        if dr["i"] < 0 or dr["i"] >= len(pts):
            dr["i"] = len(pts)
            pts.append(None)
        pts[dr["i"]] = g.apply(g.inv(m), *pt)
        s.set_marks(key, pts)

    def _remove_mark(self, s, key, i):
        self.doc.checkpoint()
        s.set_marks(key, [q for j, q in enumerate(s.p.get(key, ())) if j != i])
        self.doc_changed()

    def spread_tabs(self, n: int) -> int:
        """Rozkłada n mostków równo na każdym zamkniętym konturze zaznaczenia. Zwraca liczbę mostków."""
        it = [(s, m) for _, s, m in self._line_leaves(self.sel)]
        if not it:
            return 0
        self.doc.checkpoint()
        total = 0
        for s, m in it:
            back, pts = g.inv(m), []
            for a in self.contours(s, m):
                if g.is_closed(a):
                    d = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(a, axis=0).T))])
                    at = (np.arange(n) + 0.5) * d[-1] / n
                    pts += [g.apply(back, float(x), float(y))
                            for x, y in zip(np.interp(at, d, a[:, 0]), np.interp(at, d, a[:, 1]))]
            s.set_marks("tabs", pts)
            total += len(pts)
        self.doc_changed()
        return total

    def clear_marks(self, key: str) -> None:
        it = [s for _, s, _ in self._line_leaves(self.sel) if s.p.get(key)]
        if it:
            self.doc.checkpoint()
            for s in it:
                s.set_marks(key, ())
            self.doc_changed()

    # ------------------------------------------------------------ przyciąganie
    def _snap(self, x, y, exclude=()):
        self._snap_mark = None
        if self.snap_obj:
            if self._snap_pts is None:
                self._snap_pts = []
                for sh in self.doc.shapes:
                    for s, m in sh.leaves():
                        if s.kind == "text":
                            continue
                        for _, st, segs in s.path():
                            if len(self._snap_pts) > 20000:
                                break
                            self._snap_pts.append((id(sh), g.apply(m, *st)))
                            self._snap_pts.extend((id(sh), g.apply(m, *q[-2:])) for q in segs)
                        self._snap_pts.append((id(sh), g.apply(m, 0, 0) if s.kind != "path"
                                               else g.apply(m, *segs[0][-2:]) if segs else (0, 0)))
            r = 9 / self.zoom
            best = None
            for k, q in self._snap_pts:
                if abs(q[0] - x) < r and abs(q[1] - y) < r and k not in exclude:
                    d = math.dist(q, (x, y))
                    if d < r:
                        best, r = q, d
            if best:
                self._snap_mark = best
                return best
        if self.snap_grid:
            s = max(0.001, float(self.settings.ui.get("snap", 1.0)))
            d = self.settings.device
            gx = d.width - round((d.width - x) / s) * s if d.origin_right else round(x / s) * s
            gy = d.height - round((d.height - y) / s) * s if d.origin_front else round(y / s) * s
            if s * self.zoom > 3:
                return gx, gy
        return x, y

    # ------------------------------------------------------------ mysz
    def hit(self, pos) -> Shape | None:
        x, y = self.to_doc(pos)
        r = 5 / self.zoom
        box = QRectF(x - r, y - r, 2 * r, 2 * r)
        for top in reversed(self.doc.shapes):
            for s, m in top.leaves():
                la = self.doc.layers.get(s.layer)
                if la is not None and not la.show:
                    continue
                q = self._qpath(s, m)
                if not q.controlPointRect().adjusted(-r, -r, r, r).contains(QPointF(x, y)):
                    continue
                filled = s.kind in ("image", "text") or (la and la.cuts[0].mode != "line")
                if (filled and q.contains(QPointF(x, y))) or _stroke_hit(q, box):
                    return top
        return None

    def mousePressEvent(self, e):
        self.setFocus()
        pos = e.position()
        x, y = self.to_doc(pos)
        if e.button() == Qt.MouseButton.MiddleButton or \
                (e.button() == Qt.MouseButton.LeftButton and self._space):
            self._drag = {"mode": "pan", "pos": pos, "pan": QPointF(self.pan)}
            return
        if e.button() == Qt.MouseButton.RightButton:
            if self._poly:
                self._finish_poly(True)
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        sx, sy = (x, y) if e.modifiers() & Qt.KeyboardModifier.AltModifier else self._snap(x, y)
        if self.tool == "select":
            hs, b = self.handles() if self.sel and not any(s.locked for s in self.sel) else ({}, None)
            for n, pt in hs.items():
                q = self.T().map(QPointF(*pt))
                if abs(q.x() - pos.x()) <= HANDLE and abs(q.y() - pos.y()) <= HANDLE:
                    self._drag = {"mode": "rot" if n == "rot" else "scale", "h": n, "start": (x, y),
                                  "b": b, "orig": [(s, s.m) for s in self.sel], "moved": False}
                    return
            s = self.hit(pos)
            if s is None:
                if not (shift or ctrl):
                    self.set_selection([])
                self._drag = {"mode": "band", "start": (x, y), "add": shift or ctrl}
            else:
                if shift or ctrl:
                    self.set_selection([q for q in self.sel if q is not s] if s in self.sel
                                       else self.sel + [s])
                elif s not in self.sel:
                    self.set_selection([s])
                if self.sel and not any(q.locked for q in self.sel):
                    self._drag = {"mode": "move", "start": (x, y), "b": self.fast_bbox(self.sel),
                                  "orig": [(q, q.m) for q in self.sel], "moved": False}
        elif self.tool == "node":
            h = self._hit_node(pos)
            if h:
                self._node_sel = (h[1], h[2]) if h[0] == "node" else None
                self._drag = {"mode": "node", "hit": h, "start": (x, y),
                              "orig": self._node_shape().path(), "moved": False}
            else:
                s = self.hit(pos)
                self.set_selection([s] if s else [])
            self.update()
        elif self.tool == "tabs":
            self._press_mark(pos)
            self.update()
        elif self.tool in ("rect", "ellipse", "polygon"):
            self._drag = {"mode": "draw", "start": (sx, sy), "shape": None}
        elif self.tool == "measure":
            self._drag = {"mode": "measure", "start": (sx, sy)}
        elif self.tool == "line":
            if len(self._poly) > 2 and math.dist(self._poly[0], (sx, sy)) < 8 / self.zoom:
                self._finish_poly(True, True)
            elif not self._poly or math.dist(self._poly[-1], (sx, sy)) > 1e-6:
                self._poly.append((sx, sy))
        elif self.tool == "text":
            s = self.hit(pos)
            self.text_edit.emit(s if s and s.kind == "text" else None, sx, sy)
        elif self.tool == "laser":
            self.laser_goto.emit(x, y)
        elif self.tool == "pick":
            self.point_picked.emit(sx, sy)

    def mouseMoveEvent(self, e):
        pos = e.position()
        x, y = self.to_doc(pos)
        dr = self._drag
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        alt = bool(e.modifiers() & Qt.KeyboardModifier.AltModifier)
        if dr and dr["mode"] == "pan":
            self.pan = dr["pan"] + (pos - dr["pos"])
            self.update()
            return
        self._snap_mark = None
        snapping = self.tool not in ("select", "laser", "tabs") or (dr and dr["mode"] in ("scale",))
        if snapping and not alt:
            ex = {id(s) for s in self.sel} if dr else ()
            x, y = self._snap(x, y, ex)
        if self._poly and shift:
            a = self._poly[-1]                      # linie pod kątem co 15°
            r = math.dist(a, (x, y))
            t = round(math.atan2(y - a[1], x - a[0]) / (math.pi / 12)) * math.pi / 12
            x, y = a[0] + r * math.cos(t), a[1] + r * math.sin(t)
        self._cur = (x, y)
        mx, my = self.settings.device.to_machine(x, y)
        self.cursor_moved.emit(mx, my)
        if dr:
            m = dr["mode"]
            if m in ("move", "scale", "rot", "node", "mark") and not dr["moved"]:
                a = self.T().map(QPointF(*dr["start"]))
                if math.hypot(a.x() - pos.x(), a.y() - pos.y()) < 3:
                    return
                dr["moved"] = True
                self.doc.checkpoint()
            if m == "move":
                dx, dy = x - dr["start"][0], y - dr["start"][1]
                if shift:
                    dx, dy = (dx, 0) if abs(dx) > abs(dy) else (0, dy)
                b = dr["b"]
                if b and not alt:
                    ex = {id(s) for s in self.sel}
                    # przyciągaj środek lub najbliższy róg
                    for px, py in ((b[0], b[1]), (b[2], b[1]), (b[0], b[3]), (b[2], b[3]),
                                   ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)):
                        q = self._snap(px + dx, py + dy, ex)
                        if self._snap_mark:
                            dx, dy = q[0] - px, q[1] - py
                            break
                    else:
                        if self.snap_grid:
                            q = self._snap(b[0] + dx, b[1] + dy, ex)
                            dx, dy = (q[0] - b[0] if not shift or dx else 0,
                                      q[1] - b[1] if not shift or dy else 0)
                self._transform(dr, g.translate(dx, dy))
            elif m == "scale":
                self._scale(dr, x, y, shift, ctrl)
            elif m == "rot":
                b = dr["b"]
                c = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                a = math.degrees(math.atan2(y - c[1], x - c[0])) + 90
                if shift or ctrl:
                    a = round(a / (15 if shift else 5)) * (15 if shift else 5)
                self._transform(dr, g.rotate_at(a, *c))
                self.hint.emit(tr("Obrót: {a:.1f}°", a=-a))
            elif m == "node":
                self._node_drag(dr)
            elif m == "mark":
                self._move_mark(dr, x, y)
            elif m == "draw":
                self._draw_shape(dr, x, y, shift, ctrl)
        self.update()

    def _transform(self, dr, m):
        for s, m0 in dr["orig"]:
            s.m = g.mul(m, m0)
        self._cache_keep_changed()

    def _cache_keep_changed(self):
        # ścieżki lokalne się nie zmieniły - nie czyścimy pamięci podręcznej kształtów
        self._snap_pts = None if self._drag is None else self._snap_pts
        self.update()
        self.selection_changed.emit()

    def _scale(self, dr, x, y, shift, ctrl):
        x0, y0, x1, y1 = dr["b"]
        h = dr["h"]
        w, hh = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        ax = cx if ctrl else (x1 if "w" in h else x0)
        ay = cy if ctrl else (y1 if "n" in h else y0)
        sx = sy = 1.0
        if "e" in h or "w" in h:
            sx = (x - ax) / ((x1 if "e" in h else x0) - ax or 1e-6)
        if h[0] in "ns":
            sy = (y - ay) / ((y1 if h[0] == "s" else y0) - ay or 1e-6)
        if len(h) == 2 and not shift:                   # narożnik zachowuje proporcje
            k = max(abs(sx), abs(sy))
            sx, sy = math.copysign(k, sx), math.copysign(k, sy)
        lim = 1e-3
        sx = sx if abs(sx) * w > lim else lim / w
        sy = sy if abs(sy) * hh > lim else lim / hh
        self._transform(dr, g.scale_at(sx, sy, ax if sx != 1 else cx, ay if sy != 1 else cy))

    def _draw_shape(self, dr, x, y, shift, ctrl):
        a, b = dr["start"]
        w, h = x - a, y - b
        if self.tool == "polygon":
            r = math.hypot(w, h)
            if r > 1e-3:
                dr["shape"] = Shape.polygon(a, b, r, self.draw_opts["sides"], self.draw_opts["star"],
                                            self.cur_layer)
            return
        if shift:
            k = max(abs(w), abs(h))
            w, h = math.copysign(k, w), math.copysign(k, h)
        x0, y0 = (a - abs(w), b - abs(h)) if ctrl else (min(a, a + w), min(b, b + h))
        W, H = (2 * abs(w), 2 * abs(h)) if ctrl else (abs(w), abs(h))
        if W < 1e-3 or H < 1e-3:
            dr["shape"] = None
        elif self.tool == "rect":
            dr["shape"] = Shape.rect(x0, y0, W, H, self.draw_opts["radius"], self.cur_layer)
        else:
            dr["shape"] = Shape.ellipse(x0 + W / 2, y0 + H / 2, W / 2, H / 2, self.cur_layer)

    def mouseReleaseEvent(self, e):
        dr, self._drag = self._drag, None
        self._snap_mark = None
        if not dr:
            return
        m = dr["mode"]
        if m in ("move", "scale", "rot", "node") and dr["moved"]:
            self.doc_changed()
            self.selection_changed.emit()
        elif m == "mark" and dr["moved"]:
            self.doc_changed()
        elif m == "mark" and dr["kind"] == "tab":        # zwykły klik w mostek usuwa go
            self._remove_mark(dr["s"], "tabs", dr["i"])
        elif m == "band":
            a, b = dr["start"], self.to_doc(e.position())
            r = QRectF(QPointF(*a), QPointF(*b)).normalized()
            if r.width() * self.zoom > 3 or r.height() * self.zoom > 3:
                inside = b[0] >= a[0]
                got = []
                for s in self.doc.shapes:
                    if any(not self.doc.layer(q.layer).show for q, _ in s.leaves()):
                        continue
                    bb = s.bbox()
                    if not bb:
                        continue
                    br = QRectF(bb[0], bb[1], bb[2] - bb[0], bb[3] - bb[1])
                    if r.contains(br):
                        got.append(s)
                    elif not inside and any(_stroke_hit(self._qpath(q, mm), r)
                                            for q, mm in s.leaves()):
                        got.append(s)
                self.set_selection(list(dict.fromkeys(self.sel + got)) if dr["add"] else got)
        elif m == "draw" and dr.get("shape"):
            self.doc.checkpoint()
            self.doc.shapes.append(dr["shape"])
            self.doc.layer(dr["shape"].layer)
            self.doc_changed()
            self.set_selection([dr["shape"]])
        elif m == "measure":
            self.hint.emit(tr("Odległość: {a:.3f} mm", a=math.dist(dr['start'], self._cur)))
        self.update()

    def mouseDoubleClickEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self.tool == "line":
            self._finish_poly(True)
        elif self.tool == "node":
            h = self._hit_node(e.position())
            if h and h[0] == "seg":
                self._edit_path(lambda path: _split(path[h[1]], h[2], h[3]))
        elif self.tool == "tabs":
            it = self._hit_mark(e.position())
            if it and it[0] == "start" and it[8]:
                self._remove_mark(it[2], "start", it[4])
        elif self.tool == "select":
            s = self.hit(e.position())
            if s and s.kind == "text":
                self.text_edit.emit(s, 0, 0)
            elif s:
                self.set_selection([s])
                self.set_tool("node")

    def _finish_poly(self, keep, closed=False):
        pts, self._poly = self._poly, []
        if keep and len(pts) > 1:
            self.doc.checkpoint()
            s = Shape.path_shape(g.path_from_points(pts, closed), self.cur_layer)
            self.doc.shapes.append(s)
            self.doc.layer(self.cur_layer)
            self.doc_changed()
            self.set_selection([s])
        self.update()

    # ------------------------------------------------------------ klawiatura
    _space = False

    def event(self, e):
        # w edycji węzłów klawisze należą do płótna, a nie do skrótów menu
        if e.type() == QEvent.Type.ShortcutOverride and self.tool == "node" and self._node_sel and \
                e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        k = e.key()
        K = Qt.Key
        if k == K.Key_Space and not e.isAutoRepeat():
            self._space = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        if k == K.Key_Escape:
            if self._poly:
                self._finish_poly(False)
            elif self.tool != "select":
                self.set_tool("select")
            else:
                self.set_selection([])
            return
        if k in (K.Key_Return, K.Key_Enter) and self._poly:
            self._finish_poly(True)
            return
        if self.tool == "node" and self._node_sel and self._node_shape():
            i, j = self._node_sel
            if k in (K.Key_Delete, K.Key_Backspace):
                self._node_sel = None
                self._edit_path(lambda path: _delete_node(path, i, j))
                return
            if k == K.Key_L:
                def line(path):
                    segs = path[i][2]
                    if j < len(segs):
                        segs[j] = segs[j][-2:]
                self._edit_path(line)
                return
            if k == K.Key_S:
                self._edit_path(lambda path: _smooth(path[i], j))
                return
            if k == K.Key_B:
                self._node_sel = None
                self._edit_path(lambda path: _break(path, i, j))
                return
        arrows = {K.Key_Left: (-1, 0), K.Key_Right: (1, 0), K.Key_Up: (0, -1), K.Key_Down: (0, 1)}
        if k in arrows and self.sel and not any(s.locked for s in self.sel):
            st = 5.0
            if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                st = 20.0
            elif e.modifiers() & Qt.KeyboardModifier.ControlModifier:
                st = 1.0
            if e.modifiers() & Qt.KeyboardModifier.AltModifier:
                st = 0.1
            if not e.isAutoRepeat():
                self.doc.checkpoint()
            for s in self.sel:
                s.transform(g.translate(arrows[k][0] * st, arrows[k][1] * st))
            self.doc_changed()
            self.selection_changed.emit()
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key.Key_Space and not e.isAutoRepeat():
            self._space = False
            self.unsetCursor()
            return
        super().keyReleaseEvent(e)

    def contextMenuEvent(self, e):
        if self.tool == "line":
            return
        w = self.window()
        m = QMenu(self)
        for n in ("cut", "copy", "paste", "duplicate", "delete", None, "group", "ungroup", None,
                  "to_path", "lock", "front", "back", None, "array", "offset"):
            if n is None:
                m.addSeparator()
            elif n in getattr(w, "acts", {}):
                m.addAction(w.acts[n])
        m.exec(e.globalPos())

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.files_dropped.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])


# ------------------------------------------------------------ pomocnicze
def _unit(d) -> tuple[float, float]:
    n = math.hypot(d[0], d[1])
    return (d[0] / n, d[1] / n) if n > 0 else (1.0, 0.0)


def _unite(a: QRectF, b: QRectF) -> QRectF:
    # QRectF.united() pomija prostokąty o zerowej szerokości (proste linie)
    x0, y0 = min(a.left(), b.left()), min(a.top(), b.top())
    return QRectF(x0, y0, max(a.right(), b.right()) - x0, max(a.bottom(), b.bottom()) - y0)


def _stroke_hit(q: QPainterPath, box: QRectF) -> bool:
    """Czy linia ścieżki przecina prostokąt (a nie tylko go otacza)."""
    if not q.intersects(box):
        # ścieżki otwarte: intersects() traktuje je jak wypełnione, więc wystarczy ten test
        return False
    return not q.contains(box) or q.isEmpty()


def _at(a, sg, t):
    u = 1 - t
    if len(sg) == 2:
        return a[0] * u + sg[0] * t, a[1] * u + sg[1] * t
    k = (u ** 3, 3 * u * u * t, 3 * u * t * t, t ** 3)
    return (k[0] * a[0] + k[1] * sg[0] + k[2] * sg[2] + k[3] * sg[4],
            k[0] * a[1] + k[1] * sg[1] + k[2] * sg[3] + k[3] * sg[5])


def _split(sub, j, t):
    c, st, segs = sub
    if j == len(segs):
        segs.append(tuple(st))
        closing = True
    else:
        closing = False
    a = st if j == 0 else segs[j - 1][-2:]
    sg = segs[j]
    if len(sg) == 2:
        segs[j:j + 1] = [_at(a, sg, t), sg]
        if closing:
            segs.pop()
        return
    L = lambda p, q: (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)
    p1, p2, p3 = sg[:2], sg[2:4], sg[4:]
    q0, q1, q2 = L(a, p1), L(p1, p2), L(p2, p3)
    r0, r1 = L(q0, q1), L(q1, q2)
    m = L(r0, r1)
    segs[j:j + 1] = [(*q0, *r0, *m), (*r1, *q2, *p3)]


def _delete_node(path, i, j):
    c, st, segs = path[i]
    if j == 0:
        path[i][1] = tuple(segs[0][-2:])
        if c and len(segs[-1]) == 6 and math.dist(segs[-1][-2:], st) < 1e-6:
            segs[-1] = (*segs[-1][:4], *path[i][1])
        del segs[0]
    elif j < len(segs):
        a, b = segs[j - 1], segs[j]
        if len(a) == 6 or len(b) == 6:
            p0 = st if j == 1 else segs[j - 2][-2:]
            c1 = a[:2] if len(a) == 6 else p0
            c2 = b[2:4] if len(b) == 6 else b[-2:]
            segs[j - 1:j + 1] = [(*c1, *c2, *b[-2:])]
        else:
            del segs[j - 1]
    else:
        del segs[-1]
    if len(segs) < (2 if c else 1):
        del path[i]


def _smooth(sub, j):
    """Styczne w węźle równoległe do odcinka łączącego sąsiadów."""
    c, st, segs = sub
    pts = [st] + [s[-2:] for s in segs]
    n = len(pts)
    prev = pts[j - 1] if j > 0 else (pts[-1] if c else None)
    nxt = pts[j + 1] if j + 1 < n else (pts[0] if c else None)
    if prev is None or nxt is None:
        return
    p = pts[j]
    tx, ty = (nxt[0] - prev[0]) / 6, (nxt[1] - prev[1]) / 6
    if j > 0:
        s = segs[j - 1]
        c1 = s[:2] if len(s) == 6 else (prev[0] + (p[0] - prev[0]) / 3, prev[1] + (p[1] - prev[1]) / 3)
        segs[j - 1] = (*c1, p[0] - tx, p[1] - ty, *p)
    if j < len(segs):
        s = segs[j]
        c2 = s[2:4] if len(s) == 6 else (nxt[0] - (nxt[0] - p[0]) / 3, nxt[1] - (nxt[1] - p[1]) / 3)
        segs[j] = (p[0] + tx, p[1] + ty, *c2, *s[-2:])


def _break(path, i, j):
    c, st, segs = path[i]
    if c:                                       # zamknięty -> otwarty zaczynający się w węźle
        full = list(segs)
        if math.dist(full[-1][-2:], st) > 1e-9:
            full.append(tuple(st))
        start = st if j == 0 else segs[j - 1][-2:]
        path[i] = [False, tuple(start), full[j:] + full[:j]]
    elif 0 < j < len(segs):
        path[i] = [False, st, segs[:j]]
        path.insert(i + 1, [False, tuple(segs[j - 1][-2:]), segs[j:]])
