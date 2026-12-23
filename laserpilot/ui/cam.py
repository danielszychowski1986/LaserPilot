"""Kamera na głowicy: ciągły odczyt w osobnym wątku i widok obrazu z celownikiem."""
from __future__ import annotations

import threading
import time

import cv2
import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..core.vision import VisionError
from ..i18n import tr

SIM = -2


class Camera(QObject):
    """Wątek stale opróżnia bufor kamery, dzięki temu ostatnia klatka jest zawsze świeża."""
    frame = Signal(object)
    failed = Signal(str)

    def __init__(self, source=None):
        super().__init__()
        self.source = source             # funkcja () -> klatka dla kamery symulowanej
        self._cv = threading.Condition()
        self._last: tuple[float, np.ndarray] | None = None
        self._run_flag = threading.Event()
        self._th: threading.Thread | None = None
        self._pending = False
        self._props = False

    @property
    def on(self) -> bool:
        return self._th is not None and self._th.is_alive()

    def open(self, index: int, size=(1920, 1080)) -> None:
        self.close()
        self._last = None
        self._pending = False
        flag = self._run_flag = threading.Event()
        self._th = threading.Thread(target=self._loop, args=(index, size, flag), name="kamera", daemon=True)
        self._th.start()

    def close(self) -> None:
        self._run_flag.set()
        t, self._th = self._th, None
        if t and t is not threading.current_thread():
            t.join(3)

    def show_settings(self) -> None:
        """Okno sterownika kamery (ostrość, ekspozycja)."""
        self._props = True

    def seen(self) -> None:
        """Widok pokazał klatkę i może przyjąć następną."""
        self._pending = False

    def _loop(self, index, size, flag) -> None:
        cap = None
        try:
            if index != SIM:
                cap = cv2.VideoCapture(index, cv2.CAP_DSHOW) if hasattr(cv2, "CAP_DSHOW") else cv2.VideoCapture(index)
                if not cap.isOpened():
                    self.failed.emit(tr("Nie można otworzyć kamery nr {n}. Sprawdź, czy jest podłączona i czy "
                                        "nie używa jej inny program.", n=index))
                    return
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
            bad = 0
            while not flag.is_set():
                if cap is None:
                    t = time.monotonic()
                    f = self.source()
                    flag.wait(max(0.0, 0.06 - (time.monotonic() - t)))
                else:
                    if self._props:
                        self._props = False
                        cap.set(cv2.CAP_PROP_SETTINGS, 1)
                    ok, f = cap.read()
                    t = time.monotonic()
                    if not ok:
                        bad += 1
                        if bad > 30:
                            self.failed.emit(tr("Kamera przestała przesyłać obraz."))
                            return
                        flag.wait(0.03)
                        continue
                    bad = 0
                with self._cv:
                    self._last = (t, f)
                    self._cv.notify_all()
                if not self._pending and not flag.is_set():
                    self._pending = True
                    self.frame.emit(f)
        except Exception as e:          # noqa: BLE001 - błąd sterownika kamery nie może zamknąć programu
            self.failed.emit(tr("Błąd kamery: {e}", e=e))
        finally:
            if cap is not None:
                cap.release()

    def wait(self, after: float, abort=None, timeout=4.0) -> np.ndarray:
        """Klatka zrobiona po chwili after (time.monotonic)."""
        end = time.monotonic() + timeout
        with self._cv:
            while self._last is None or self._last[0] < after:
                if not self.on:
                    raise VisionError(tr("Kamera jest wyłączona."))
                if time.monotonic() > end:
                    raise VisionError(tr("Kamera nie przesyła obrazu."))
                if abort is not None and abort.is_set():
                    break
                self._cv.wait(0.1)
            if self._last is None:
                raise VisionError(tr("Kamera nie przesyła obrazu."))
            return self._last[1]


def to_image(f: np.ndarray) -> QImage:
    f = np.ascontiguousarray(f)
    h, w = f.shape[:2]
    return QImage(f.data, w, h, 3 * w, QImage.Format.Format_BGR888).copy()


class CameraView(QWidget):
    clicked = Signal(float, float)       # piksel obrazu
    double = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(420, 260)
        self.im: QImage | None = None
        self.marks = []                  # [(x, y, średnica, czy główny)]
        self.text = ""
        self.message = ""

    def set_frame(self, f) -> None:
        self.im = to_image(f)
        self.update()

    def _rect(self) -> QRectF:
        if self.im is None:
            return QRectF(self.rect())
        k = min(self.width() / self.im.width(), self.height() / self.im.height())
        w, h = self.im.width() * k, self.im.height() * k
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#1a1d21"))
        r = self._rect()
        if self.im is None:
            p.setPen(QColor("#aab3bf"))
            p.drawText(self.rect().adjusted(20, 20, -20, -20),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.message)
            p.end()
            return
        p.drawImage(r, self.im)
        c, k = r.center(), r.width() / self.im.width()
        p.setPen(QPen(QColor(255, 60, 60, 220), 1))
        p.drawLine(QPointF(r.left(), c.y()), QPointF(r.right(), c.y()))
        p.drawLine(QPointF(c.x(), r.top()), QPointF(c.x(), r.bottom()))
        for x, y, d, main in self.marks:
            q = QPointF(r.left() + (x + 0.5) * k, r.top() + (y + 0.5) * k)
            p.setPen(QPen(QColor("#2bd46a" if main else "#f0b429"), 2.5 if main else 1.5))
            p.drawEllipse(q, d * k / 2 + 3, d * k / 2 + 3)
            if main:
                p.drawLine(q - QPointF(6, 0), q + QPointF(6, 0))
                p.drawLine(q - QPointF(0, 6), q + QPointF(0, 6))
        if self.text:
            p.setFont(QFont("Segoe UI", 9))
            w = p.fontMetrics().horizontalAdvance(self.text) + 14
            b = QRectF(r.left() + 6, r.bottom() - 28, w, 22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(20, 24, 30, 200))
            p.drawRoundedRect(b, 4, 4)
            p.setPen(QColor("white"))
            p.drawText(b, Qt.AlignmentFlag.AlignCenter, self.text)
        p.end()

    def _px(self, e):
        r = self._rect()
        k = r.width() / self.im.width()
        x, y = (e.position().x() - r.left()) / k - 0.5, (e.position().y() - r.top()) / k - 0.5
        return (x, y) if 0 <= x < self.im.width() and 0 <= y < self.im.height() else None

    def mousePressEvent(self, e):
        if self.im is not None and e.button() == Qt.MouseButton.LeftButton and (q := self._px(e)):
            self.clicked.emit(*q)

    def mouseDoubleClickEvent(self, e):
        if self.im is not None and (q := self._px(e)):
            self.double.emit(*q)
