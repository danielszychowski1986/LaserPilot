"""Samokontrola: LaserPilot.exe --test raport.txt

Sprawdza, czy w gotowym programie są wszystkie biblioteki i pliki. Nie łączy się z żadną maszyną
i nie rusza ustawień użytkownika.
"""
from __future__ import annotations

import os
import sys
import tempfile
import traceback
from pathlib import Path


def run(report: str) -> int:
    os.environ["LASERPILOT_HOME"] = tempfile.mkdtemp(prefix="lp_autotest_")
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv[:1])
    lines, bad = [], 0

    def check(name, fn):
        nonlocal bad
        try:
            r = fn()
            if r is False:
                raise AssertionError("wynik niezgodny")
            lines.append(f"OK    {name}" + (f": {r}" if isinstance(r, str) else ""))
        except Exception:      # noqa: BLE001 - raport ma objąć wszystkie punkty
            bad += 1
            lines.append(f"BŁĄD  {name}\n{traceback.format_exc()}")

    from . import __version__, i18n
    from .core.devices import Device, new_device
    from .core.job import JobOptions
    from .core.model import Document, Shape
    from .core.planner import build_plan
    dev, tmp = Device(link="sim"), Path(tempfile.mkdtemp(prefix="lp_autotest_"))
    doc = Document()
    doc.shapes += [Shape.rect(100, 100, 60, 40), Shape("text", 1, (1, 0, 0, 1, 200, 100),
                                                       {"text": "Łódź", "size": 12, "font": "Arial"})]
    doc.layer(1).cuts[0].mode = "fill"

    def window():
        from .ui.about import ROOT, AboutDialog
        from .ui.main import MainWindow
        w = MainWindow()
        w.show()
        app.processEvents()
        for f in ("LICENCJA.txt", "LICENCJE-BIBLIOTEK.txt", "ZMIANY.md", "PLANY.md"):
            assert (ROOT / f).is_file(), f
        assert AboutDialog(w).tabs.count() == 5 and not w.windowIcon().isNull()
        w.machine.shutdown()
        w.hide()

    def files():
        from .formats import export_dxf, export_svg, import_file
        for ext, fn in (("svg", export_svg), ("dxf", export_dxf)):
            p = str(tmp / f"a.{ext}")
            fn(doc, p, None)
            assert import_file(p, dev)[0], ext

    def pdf():
        from PySide6.QtGui import QPainter, QPdfWriter

        from .formats import import_file
        p = str(tmp / "a.pdf")
        q = QPdfWriter(p)
        g = QPainter(q)
        g.drawRect(100, 100, 2000, 1000)
        g.end()
        assert import_file(p, dev)[0]

    def jobs():
        from . import drivers
        plan = build_plan(doc)
        for d in (dev, new_device("gcc"), new_device("grbl"), new_device("m2")):
            assert sum(map(len, drivers.build_job(plan, d, JobOptions()))) > 100, d.kind

    def vision():
        import cv2
        import numpy as np
        a = np.full((200, 200), 255, np.uint8)
        cv2.circle(a, (100, 90), 30, 0, -1)
        assert len(cv2.findContours(255 - a, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]) == 1
        return f"OpenCV {cv2.__version__}"

    def nesting():
        from .core import nest
        r = nest.Nester(nest.parts_of([Shape.polygon(0, 0, 20, 3) for _ in range(6)]), (0, 0, 300, 200)).solve(0)
        return len(r.placed) == 6 and not r.left

    def lens():
        import numpy as np
        import pypdfium2 as pdfium

        from .core import lens as le
        from .ui.dialogs import board_pdf
        p = str(tmp / "plansza.pdf")
        board_pdf(p)
        with pdfium.PdfDocument(p) as d:
            a = d[0].render(scale=1.5, grayscale=True).to_numpy()
            assert le.find_board(np.ascontiguousarray(a.reshape(a.shape[0], a.shape[1]))) is not None
        k = le.Lens("fisheye", np.array([[400., 0, 500], [0, 400, 300], [0, 0, 1]]), np.zeros(4), (1000, 600))
        assert np.allclose(k.raw(k.ideal([(200, 100)])), (200, 100), atol=.01)
        return k.warp(np.zeros((600, 1000, 3), np.uint8), k.view(), (500, 300)).shape == (300, 500, 3)

    def others():
        import segno
        import libusb_package
        import serial.tools.list_ports
        import shapely
        import usb.backend.libusb1 as libusb
        from PIL import features
        serial.tools.list_ports.comports()              # sama lista portów, żaden nie jest otwierany
        assert segno.make("LaserPilot").symbol_size()[0] > 20 and features.check("jpg") and features.check("zlib")
        assert libusb.get_backend(find_library=libusb_package.find_library) is not None     # niczego nie otwiera
        return f"shapely {shapely.__version__}"

    def drivers_():
        from . import usbdrivers as u
        for d in u.DRIVERS.values():                    # samo sprawdzenie plików i stanu, bez instalacji
            assert d.url or u.local(d), d.id
            u.installed(d), u.state(d)
        return ", ".join(d.id for d in u.DRIVERS.values() if u.local(d))

    check("tłumaczenia", lambda: "en" in i18n.available())
    for name, fn in (("okno programu", window), ("SVG i DXF", files), ("PDF", pdf), ("zadania Ruida, GCC, GRBL i M2", jobs),
                     ("obraz i kamera", vision), ("układanie części", nesting), ("korekcja obiektywu", lens), ("pozostałe biblioteki", others),
                     ("sterowniki USB", drivers_)):
        check(name, fn)
    lines.insert(0, f"LaserPilot {__version__}, Python {sys.version.split()[0]}, błędów: {bad}")
    Path(report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if bad else 0
