"""Interfejs + symulator sterownika: pełna droga od projektu do ruchu głowicy."""
import time

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest

from laserpilot.core import geometry as g
from laserpilot.core.devices import Device, Settings
from laserpilot.core.model import Cut, Document, Shape
from laserpilot.ruida.rdfile import parse_rd


@pytest.fixture
def win(qapp, monkeypatch):
    from laserpilot.ui import control, main
    msgs = []
    for mod in (main, control):
        monkeypatch.setattr(mod, "ask", lambda *a, **k: msgs.append(a[2]) or True)
        monkeypatch.setattr(mod, "warn", lambda parent, text, *a: msgs.append(text))
    s = Settings()
    s.devices = [Device(name="Symulator", link="sim", width=900, height=600, origin_right=True,
                        max_power=80, frame_speed=1000)]
    s.current = 0
    w = main.MainWindow(s)
    w.msgs = msgs
    w.resize(1300, 850)
    w.show()
    qapp.processEvents()
    w.canvas.fit()
    yield w
    w.canvas.doc.dirty = False
    w.close()
    qapp.processEvents()


def wait(qapp, cond, t=10.0):
    end = time.monotonic() + t
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def connect(qapp, w):
    w.toggle_connection()
    assert wait(qapp, lambda: w.machine.is_connected and "x" in w.machine.last and not w.machine.busy)
    sim = w.machine._sim.m
    sim.speedup = 200.0
    return sim


def drag(c, a, b, mod=Qt.KeyboardModifier.NoModifier):
    T = c.T()
    pa, pb = T.map(QPointF(*a)), T.map(QPointF(*b))
    L, N = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton

    def ev(t, p, bt, bts):
        q = QMouseEvent(t, p, c.mapToGlobal(p), bt, bts, mod)
        {QEvent.Type.MouseButtonPress: c.mousePressEvent, QEvent.Type.MouseMove: c.mouseMoveEvent,
         QEvent.Type.MouseButtonRelease: c.mouseReleaseEvent}[t](q)
    ev(QEvent.Type.MouseButtonPress, pa, L, L)
    for i in range(1, 6):
        ev(QEvent.Type.MouseMove, pa + (pb - pa) * i / 5, N, L)
    ev(QEvent.Type.MouseButtonRelease, pb, L, N)


def test_draw_move_scale_undo(win, qapp):
    c = win.canvas
    c.set_tool("rect")
    drag(c, (100, 100), (200, 150))
    s, = c.doc.shapes
    assert s.bbox() == pytest.approx((100, 100, 200, 150), abs=1.01)
    c.set_tool("select")
    b = s.bbox()
    drag(c, (b[0], 125), (b[0] + 50, 125 + 20))
    assert c.doc.shapes[0].bbox()[0] == pytest.approx(b[0] + 50, abs=1.01)
    b = c.doc.shapes[0].bbox()
    drag(c, (b[2], b[3]), (b[2] + 100, b[3] + 50))
    n = c.doc.shapes[0].bbox()
    assert (n[2] - n[0]) / (n[3] - n[1]) == pytest.approx((b[2] - b[0]) / (b[3] - b[1]), rel=1e-6)
    assert n[2] - n[0] > b[2] - b[0] + 50
    for _ in range(3):
        win.acts["undo"].trigger()
    assert c.doc.shapes == []
    win.acts["redo"].trigger()
    assert len(c.doc.shapes) == 1


def test_node_edit(win):
    c = win.canvas
    win.add_shapes([Shape.rect(100, 100, 100, 100)])
    c.set_tool("node")
    drag(c, (200, 200), (250, 250), Qt.KeyboardModifier.AltModifier)
    assert c.doc.shapes[0].bbox() == pytest.approx((100, 100, 250, 250), abs=.6)
    c._node_sel = (0, 0)
    QTest.keyClick(c, Qt.Key.Key_Delete)
    assert len(c.doc.shapes) == 1 and len(c.doc.shapes[0].p["path"][0][2]) < 4


def test_number_bar_uses_machine_coordinates(win):
    win.add_shapes([Shape.rect(0, 0, 100, 50)])
    n = win.numbers
    n.dots.set((0, 0))
    n.refresh()
    assert (n.x.value(), n.y.value()) == (900, 0)
    n.x.setValue(800)
    assert win.canvas.doc.shapes[0].bbox() == pytest.approx((100, 0, 200, 50))
    n.w.setValue(200)
    assert win.canvas.doc.shapes[0].bbox() == pytest.approx((100, 0, 300, 100))
    n.a.setValue(90)
    b = win.canvas.doc.shapes[0].bbox()
    assert (b[2] - b[0], b[3] - b[1]) == pytest.approx((100, 200))


def test_all_actions_without_dialogs(win, qapp):
    """Każda komenda bez okna dialogowego działa na typowym zaznaczeniu."""
    skip = {"new", "open", "import", "lb_import", "save", "save_as", "export", "notes", "quit", "to_bitmap", "close_path",
            "prefs", "offset", "fillet", "trace", "qr", "vars", "mat_test", "int_test", "pack", "array",
            "circ", "along", "devices", "drivers", "keys", "about", "optimize", "connect", "save_rd", "camera", "pnc",
            "preview", "t_text"}
    for k, a in win.acts.items():
        if k in skip:
            continue
        win.new_doc()
        win.add_shapes([Shape.rect(10, 10, 50, 50), Shape.ellipse(60, 40, 20, 20), Shape.polygon(100, 100, 20)])
        a.trigger()
        qapp.processEvents()
        assert win.canvas.grab().width() > 0, k


@pytest.mark.sim
def test_job_reaches_machine(win, qapp):
    sim = connect(qapp, win)
    win.add_shapes([Shape.rect(100, 50, 40, 20)])
    win.canvas.doc.layer(0).cuts = [Cut(speed=200, max_power=40, min_power=20)]
    win.start_job()
    assert wait(qapp, lambda: "uruchomione" in win.console.out.toPlainText()), win.msgs
    assert wait(qapp, lambda: not win.machine.last.get("running") and win.machine.last["x"] > 100)
    # x maszyny liczone od prawej strony
    assert 760 - 0.1 <= win.machine.last["x"] <= 800.1 and 50 - .1 <= win.machine.last["y"] <= 70.1
    assert win.msgs == []


@pytest.mark.sim
def test_power_limit_and_bounds(win, qapp):
    connect(qapp, win)
    win.add_shapes([Shape.rect(100, 50, 40, 20)])
    win.canvas.doc.layer(0).cuts = [Cut(speed=200, max_power=95)]
    assert win.make_job(True)
    assert "95 %" in win.msgs[-1]
    win.canvas.doc.shapes[0].transform(g.translate(850, 0))
    assert win.make_job(True) is None and "poza pole" in win.msgs[-1]
    win.canvas.doc.shapes[0].transform(g.translate(-990 + 41, 0))      # 1 mm od krawędzi
    win.canvas.doc.layer(0).cuts = [Cut(mode="fill", speed=300, max_power=20)]
    assert win.make_job(True) and "rozpęd" in win.msgs[-1]
    win.canvas.doc.shapes[0].transform(g.translate(949, 0))
    win.canvas.doc.layer(0).cuts = [Cut(speed=200, max_power=95)]
    # tryb od bieżącej pozycji: głowica w zerze (tył-prawo), projekt w prawo od niej się nie mieści
    d = win.canvas.doc
    d.shapes[0].transform(g.translate(-600, 100))
    d.layer(0).cuts[0].max_power = 20
    d.start_from, d.job_origin = "current", (0, 0)
    assert win.make_job(True) is None
    d.job_origin = (2, 0)
    assert win.make_job(True)


@pytest.mark.sim
def test_frame_visits_corners_with_laser_off(win, qapp):
    sim = connect(qapp, win)
    win.add_shapes([Shape.rect(100, 50, 40, 20)])
    win.frame_job(False)
    seen = set()

    def done():
        seen.add((round(win.machine.last["x"]), round(win.machine.last["y"])))
        return "Ramka zakończona" in win.console.out.toPlainText()
    assert wait(qapp, done, 20)
    assert (win.machine.last["x"], win.machine.last["y"]) == pytest.approx((800, 50))
    assert win.msgs == []


@pytest.mark.sim
def test_stop_interrupts(win, qapp):
    sim = connect(qapp, win)
    sim.speedup = 1.0
    win.add_shapes([Shape.rect(100, 50, 400, 300)])
    win.canvas.doc.layer(0).cuts = [Cut(speed=20, max_power=40)]
    win.start_job()
    assert wait(qapp, lambda: win.machine.last.get("running"))
    win.pause_job()
    assert wait(qapp, lambda: win.machine.last.get("paused"))
    win.pause_job()
    assert wait(qapp, lambda: not win.machine.last.get("paused"))
    win.stop_job()
    assert wait(qapp, lambda: not win.machine.last.get("running") and not win.machine.last.get("moving"), 5)


@pytest.mark.sim
def test_jog_clamped_to_bed(win, qapp):
    connect(qapp, win)
    mp = win.move_panel
    mp.dist.setValue(100)
    mp.jog(1, 0)                         # w prawo od zera po prawej: brak ruchu
    assert "krawędzi" in win.hint.text()
    mp.jog(-1, 0)
    assert wait(qapp, lambda: abs(win.machine.last["x"] - 100) < .01)
    mp.goto(5000, 0)
    assert "poza polem" in win.hint.text()


@pytest.mark.sim
def test_controller_files_and_params(win, qapp):
    from laserpilot.ui.control import FilesDialog, ParamsDialog
    connect(qapp, win)
    win.add_shapes([Shape.rect(100, 50, 40, 20)])
    win.machine.upload("TEST1", win.make_job(False))
    assert wait(qapp, lambda: "TEST1 zapisany" in win.console.out.toPlainText())
    f = win._show(FilesDialog(win))
    assert wait(qapp, lambda: f.l.count() == 1) and "TEST1" in f.l.item(0).text()
    f.l.setCurrentRow(0)
    f.delete()
    assert wait(qapp, lambda: f.l.count() == 0)
    f.close()
    q = win._show(ParamsDialog(win))
    assert wait(qapp, lambda: q.t.rowCount() > 5, 30)
    q.unlock.setChecked(True)
    r = next(i for i, x in enumerate(q.rows) if x.addr == 0x0026)
    q.t.item(r, 2).setText("900")
    assert q.edits == {}
    q.t.item(r, 2).setText("850,5")
    assert q.edits == {0x0026: 850500}
    q.write()
    assert "850.5" in win.msgs[-1]
    assert wait(qapp, lambda: q.raw.get(0x0026) == 850500, 30)
    q.close()


def test_preview_render(win, qapp):
    from laserpilot.ui.preview import PreviewDialog, Timeline, render
    win.add_shapes([Shape.rect(100, 50, 40, 20, layer=0), Shape.ellipse(300, 200, 50, 30, 1)])
    win.canvas.doc.layer(1).cuts = [Cut(mode="fill", speed=300, interval=.2)]
    plan = win.make_plan()
    tl = Timeline(plan, win.settings.device, (0, 0))
    full = render(tl, 900, 600, 1, 0, 0, tl.total)
    half = render(tl, 900, 600, 1, 0, 0, tl.total * .5)
    dark = lambda a: int((a.min(axis=2) < 200).sum())
    assert 0 < dark(half) < dark(full)
    assert full[200, 300].tolist() == [255, 0, 0]              # wypełnienie w kolorze warstwy 01
    d = PreviewDialog(win, plan, win.settings.device, (0, 0))
    d.show()
    d.toggle()
    QTest.qWait(150)
    assert d.view.T < tl.total
    d.close()


def test_print_and_cut(win, qapp):
    win.add_shapes([Shape.rect(100, 100, 100, 100)])
    win.pnc.update({("d", 0): (100, 100), ("d", 1): (200, 100), ("m", 0): (300, 300), ("m", 1): (300, 400),
                    "on": True, "scale": True})
    assert win.make_plan().bbox() == pytest.approx((200, 300, 300, 400), abs=.05)


def test_save_rd_and_project(win, qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    win.add_shapes([Shape.rect(100, 100, 100, 50)])
    f = tmp_path / "a.rd"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(f), ""))
    win.save_rd()
    job = parse_rd(f.read_bytes())
    assert job.checksum_ok and job.bbox == (700000, 100000, 800000, 150000)
    win._save(str(tmp_path / "p.lpr"))
    win.new_doc()
    win.open_path(str(tmp_path / "p.lpr"))
    assert win.canvas.doc.shapes[0].bbox() == pytest.approx((100, 100, 200, 150))
    win.new_doc()
    win.import_paths([str(f)])
    assert win.canvas.doc.shapes[0].bbox() == pytest.approx((100, 100, 200, 150))


def test_layers_panel_and_editor(win, qapp):
    from laserpilot.ui.layers import CutEditor
    win.add_shapes([Shape.rect(100, 100, 10, 10, layer=2), Shape.rect(1, 1, 5, 5, layer=0)])
    p = win.layers
    assert p.rows == [2, 0]
    p._move(1) if p.current() == 2 else (p.select_layer(2), p._move(1))
    assert p.rows == [0, 2]
    p.select_layer(2)
    p.speed.setValue(33)
    assert win.canvas.doc.layer(2).cuts[0].speed == 33
    d = CutEditor(win, win.canvas.doc.layer(2), True)
    d._add()
    d.tabs.widget(1).f["mode"].setCurrentIndex(1)
    d.tabs.widget(1).lpi.setValue(508)
    d.accept()
    assert [c.mode for c in d.layer.cuts] == ["line", "fill"]
    assert d.layer.cuts[1].interval == pytest.approx(.05)
    assert len(win.canvas.doc.layer(2).cuts) == 1        # anulowanie/OK dopiero po zatwierdzeniu


def test_dialogs_open(win, qapp, monkeypatch):
    from laserpilot.ui import dialogs, props
    from laserpilot.ui.widgets import Form
    monkeypatch.setattr(Form, "exec", lambda self: (self.show(), qapp.processEvents(), self.hide(), 1)[-1])
    win.add_shapes([Shape.rect(100, 100, 100, 50), Shape.ellipse(150, 150, 20, 20)])
    n = len(win.canvas.doc.shapes)
    win.grid_array()
    assert len(win.canvas.doc.shapes) == n + 16
    win.canvas.set_selection(win.canvas.doc.shapes[:1])
    win.circular_array()
    win.canvas.set_selection(win.canvas.doc.shapes[:1])
    win.offset()
    win.variables()
    win.optimize_dialog()
    win.prefs()
    win.qr()
    win.canvas.doc.dirty = False
    win.generated(dialogs.material_test(win))
    assert len(win.canvas.doc.used_layers()) == 7
    assert win.make_plan().ops
    win.canvas.doc.dirty = False
    win.generated(dialogs.interval_test(win))
    d = dialogs.DeviceDialog(win)
    d.add()
    d.f["origin"].set("lb")
    d.accept()
    assert len(d.devs) == 2 and d.devs[1].origin_front and not d.devs[1].origin_right
    t = props.TextDialog(win, {"text": "Ala {serial:3}"}, win.canvas.doc.variables)
    assert t.params()["shown"] == "Ala 001"


def test_trace_dialog(win, qapp, monkeypatch):
    from PIL import Image, ImageDraw
    from laserpilot.core.raster import to_png
    from laserpilot.ui import dialogs
    im = Image.new("L", (200, 200), 255)
    ImageDraw.Draw(im).ellipse((40, 40, 160, 160), fill=0)
    s = Shape.image(to_png(im), 100, 100, 200, 200)
    win.add_shapes([s])
    monkeypatch.setattr(dialogs.TraceDialog, "ask", lambda self: self.grab() is not None)
    win.trace_dialog()
    assert win.canvas.doc.shapes[1].bbox() == pytest.approx((170, 170, 230, 230), abs=1)


def test_camera_calibration(win, qapp):
    import cv2
    from laserpilot.ui.dialogs import CameraDialog
    d = CameraDialog(win)
    dev = win.settings.device
    # sztuczna kamera: rzut perspektywiczny stołu z czterema kolorowymi polami
    bed = np.full((600, 900, 3), 255, np.uint8)
    cv2.circle(bed, (450, 300), 12, (0, 0, 255), -1)
    H = cv2.getPerspectiveTransform(np.float32([[0, 0], [900, 0], [900, 600], [0, 600]]),
                                    np.float32([[100, 80], [1150, 40], [1250, 700], [30, 690]]))
    d.frame = cv2.warpPerspective(bed, H, (1280, 720))
    pts = np.float32([dev.from_machine(a.value(), b.value()) for a, b in d.f]).reshape(-1, 1, 2)
    d.pts = cv2.perspectiveTransform(pts, H)[:, 0].tolist()
    d.solve()
    d.overlay()
    im = win.canvas.camera.toImage()
    c = im.pixelColor(im.width() // 2, im.height() // 2)
    assert c.red() > 200 and c.green() < 90
    d.close()


@pytest.mark.sim
def test_link_loss_is_reported(win, qapp):
    connect(qapp, win)
    win.machine.POLL, win.machine.MAX_FAILS = .05, 2
    win.machine._link.timeout = .2
    win.machine._sim.stop()
    assert wait(qapp, lambda: not win.machine.is_connected, 40)
    assert win.panel.conn.isEnabled() and not win.panel.start.isEnabled()


def test_translation_file_from_menu(win, monkeypatch, tmp_path):
    from laserpilot.ui import main as m
    from laserpilot.ui.widgets import Form
    opened, warned = [], []
    monkeypatch.setenv("LASERPILOT_HOME", str(tmp_path))
    monkeypatch.setattr(Form, "ask", lambda self: True)
    monkeypatch.setattr(m.QDesktopServices, "openUrl", lambda u: opened.append(u.toLocalFile()))
    monkeypatch.setattr(m, "warn", lambda *a: warned.append(a[-1]))
    win.translations()
    assert (tmp_path / "jezyki" / "de.po").is_file() and opened and not warned
    monkeypatch.setattr(Form, "val", lambda self, k: "Niemiecki")
    win.translations()                      # zły kod języka: komunikat zamiast błędu
    assert len(warned) == 1 and len(opened) == 1


def test_every_window_opens_and_closes(win, qapp):
    """Każde okno z menu da się otworzyć i zamknąć; awaria Qt przerwałaby cały test."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QDialog
    opened = {}

    def close_all(k):
        for _ in range(5):
            d = QApplication.activeModalWidget()
            if d is None:
                break
            opened[k] = type(d).__name__
            d.close()
        else:
            raise AssertionError(k)
    for k in ("open", "import", "lb_import", "save_as", "export", "notes", "to_bitmap", "close_path", "prefs", "offset",
              "fillet", "trace", "qr", "vars", "mat_test", "int_test", "pack", "array", "circ", "devices", "keys",
              "about", "optimize", "save_rd", "camera", "pnc", "preview"):
        win.new_doc()
        win.add_shapes([Shape.rect(10, 10, 50, 50), Shape.ellipse(60, 40, 20, 20)])
        t = QTimer()
        t.setInterval(60)
        t.timeout.connect(lambda k=k: close_all(k))
        t.start()
        win.acts[k].trigger()
        qapp.processEvents()
        t.stop()
        for d in win.findChildren(QDialog):                     # okna niemodalne
            if d.isVisible():
                opened[k] = type(d).__name__
                d.close()
        qapp.processEvents()
    assert {"lb_import", "devices", "prefs", "about", "optimize", "array", "preview", "pnc"} <= set(opened), opened


def test_no_field_hides_a_qt_function():
    """Pole o nazwie funkcji Qt (np. self.done w QDialog) może wywrócić program bez śladu w dzienniku."""
    import ast
    import importlib
    import pathlib

    import laserpilot
    root = pathlib.Path(laserpilot.__file__).parent
    # te funkcje nie są wirtualne, Qt nigdy nie woła ich przez Pythona
    harmless = {("MovePanel", "pos"), ("NumberBar", "x"), ("NumberBar", "y"), ("VisionDialog", "size")}
    bad = set()
    for f in (root / "ui").glob("*.py"):
        mod = importlib.import_module(f"laserpilot.ui.{f.stem}" if f.stem != "__init__" else "laserpilot.ui")
        for c in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            cls = getattr(mod, c.name, None) if isinstance(c, ast.ClassDef) else None
            qt = [b for b in getattr(cls, "__mro__", ()) if b.__module__.startswith("PySide6")]
            for n in ast.walk(c) if qt else ():
                if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name) \
                        and n.value.id == "self" and any(hasattr(b, n.attr) for b in qt):
                    bad.add((c.name, n.attr))
    assert bad <= harmless, bad - harmless


def test_about_window(win):
    """Informacja o AI i plan wersji są, a patentów i zdania o niezależności nie ma."""
    from laserpilot.ui.about import AboutDialog
    d = AboutDialog(win)
    names = [d.tabs.tabText(i) for i in range(d.tabs.count())]
    text = "\n".join(d.tabs.widget(i).toPlainText() for i in range(d.tabs.count()))
    assert names == ["O programie", "Licencja", "Biblioteki", "Zmiany", "Kolejne wersje"]
    assert "sztucznej inteligencji" in d.tabs.widget(0).toPlainText() and "M2 Nano" in d.tabs.widget(4).toPlainText()
    assert "przyjazna w obsłudze" in d.tabs.widget(0).toPlainText() and "GRBL" in d.tabs.widget(3).toPlainText()
    assert not any(t in text.lower() for t in ("patent", "niezależny", "nie jest związan", "brak pliku"))


def test_app_icon_in_all_sizes():
    from laserpilot.ui.widgets import icon
    for s in (16, 24, 32, 48, 256):
        im = icon("app").pixmap(s, s).toImage()
        assert im.width() == s and im.pixelColor(s // 2, s // 4).alpha() == 255 and im.pixelColor(0, 0).alpha() == 0
