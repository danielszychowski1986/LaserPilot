"""PDF do wydrukowania: projekt w skali 1:1 razem ze znacznikami do cięcia z kamerą."""
from __future__ import annotations

import os

from PySide6.QtCore import QMarginsF, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QImage, QPageLayout, QPageSize, QPainter, QPainterPath, QPdfWriter, QPen, QTransform

from ..core.model import Document, layer_color
from ..i18n import tr

PAGES = {"A4": (210, 297), "A3": (297, 420), "A2": (420, 594), "A1": (594, 841)}


def _path(path) -> QPainterPath:
    q = QPainterPath()
    for closed, st, segs in path:
        q.moveTo(*st)
        for s in segs:
            q.lineTo(*s) if len(s) == 2 else q.cubicTo(*s)
        if closed:
            q.closeSubpath()
    return q


def export_print_pdf(doc: Document, fn: str, marks, page="", lines=True, solid=True, margin=5.0) -> None:
    """marks: kształty będące znacznikami; page: nazwa z PAGES albo "" = strona według projektu."""
    b = doc.bbox()
    if not b:
        raise ValueError(tr("Projekt jest pusty."))
    w, h = b[2] - b[0], b[3] - b[1]
    if page:
        pw, ph = PAGES[page]
        if (w > h) != (pw > ph):
            pw, ph = ph, pw
        if w > pw or h > ph:
            raise ValueError(tr("Projekt {w:.0f} × {h:.0f} mm nie mieści się na stronie {p}.", w=w, h=h, p=page))
    else:
        pw, ph = w + 2 * margin, h + 2 * margin
    wr = QPdfWriter(fn)
    wr.setResolution(1200)
    wr.setPageSize(QPageSize(QSizeF(pw, ph), QPageSize.Unit.Millimeter, "", QPageSize.SizeMatchPolicy.ExactMatch))
    wr.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter)
    p = QPainter()
    if not p.begin(wr):
        raise OSError(tr("Nie można zapisać pliku {f}.", f=os.path.basename(fn)))
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    k = 1200 / 25.4
    base = QTransform(k, 0, 0, k, ((pw - w) / 2 - b[0]) * k, ((ph - h) / 2 - b[1]) * k)
    ids = {id(s) for s in marks}
    leaves = [(s, m) for top in doc.shapes for s, m in top.leaves()]
    for images in (True, False):                     # obrazy pod liniami
        for s, m in leaves:
            if (s.kind == "image") != images:
                continue
            p.setTransform(QTransform(*m) * base)
            if images:
                im = QImage.fromData(s.p["png"])
                p.drawImage(QRectF(-s.p["w"] / 2, -s.p["h"] / 2, s.p["w"], s.p["h"]), im)
                continue
            sx = max(1e-9, abs(m[0] * m[3] - m[1] * m[2]) ** 0.5)
            if id(s) in ids:
                closed = all(c for c, _, _ in s.path())
                full = solid and closed
                p.setPen(Qt.PenStyle.NoPen if full else QPen(QColor("black"), 0.6 / sx))
                p.setBrush(QColor("black") if full else Qt.BrushStyle.NoBrush)
            elif lines:
                p.setPen(QPen(QColor(layer_color(s.layer)), 0.1 / sx))
                p.setBrush(Qt.BrushStyle.NoBrush)
            else:
                continue
            p.drawPath(_path(s.path()))
    p.end()


__all__ = ["PAGES", "export_print_pdf"]
