"""Znaczniki druku w programie: symulator sterownika + symulowana kamera, od kalibracji po cięcie."""
import numpy as np
import pytest

from laserpilot.core import geometry as g
from laserpilot.core import vision as v
from laserpilot.core.devices import new_device
from laserpilot.core.model import TOOL_BASE, Shape
from tests.test_ui import connect, wait, win  # noqa: F401 - win to fixture


@pytest.fixture
def dlg(win, qapp, monkeypatch):  # noqa: F811
    from laserpilot.ui import vision
    monkeypatch.setattr(vision, "ask", lambda *a, **k: win.msgs.append(a[2]) or True)
    monkeypatch.setattr(vision, "warn", lambda parent, text, *a: win.msgs.append(text))
    monkeypatch.setattr(vision.Form, "ask", lambda self: True)
    w = win.canvas.doc
    w.shapes.append(Shape.rect(300, 200, 160, 100))
    win.canvas.doc_changed()
    d = win.vision()
    assert win.vision() is d                       # drugie wywołanie nie otwiera drugiego okna
    yield d
    d.close()
    qapp.processEvents()


def idle(qapp, d, t=30):
    assert wait(qapp, lambda: d._abort is None, t), d.msg.text()


def test_marks_in_design(dlg, win, qapp, tmp_path, monkeypatch):  # noqa: F811
    from laserpilot.ui import vision
    dlg.find_design()
    assert "nie ma takich" in win.msgs[-1]
    dlg.insert()
    j = win.vis
    assert len(j.design) == 4 and len(win.canvas.doc.shapes) == 5
    assert all(s.layer == TOOL_BASE for s in win.canvas.doc.shapes[1:])
    c = np.array(j.design)
    assert c[0][0] < 300 and c[0][1] > 300         # nr 1: lewy przód, potem przeciwnie do wskazówek
    assert c[1][0] > 460 and c[1][1] > 300
    from laserpilot.formats import import_file
    f = str(tmp_path / "druk.pdf")
    monkeypatch.setattr(vision.QFileDialog, "getSaveFileName", lambda *a: (f, ""))
    dlg.pdf()
    s, _ = import_file(f, win.settings.device)
    m = v.design_marks(s, "disc", 6)
    assert len(m) == 4
    P = sorted((x, y) for x, y, _ in m)
    Q = sorted(j.design)
    assert np.allclose(np.diff(P, axis=0), np.diff(Q, axis=0), atol=0.02)      # skala 1:1
    # znaczniki, które miały być cięte, trafiają na warstwę pomocniczą
    for q in win.canvas.doc.shapes[1:]:
        q.layer = 0
    dlg.find_design()
    assert all(s.layer == TOOL_BASE for s in win.canvas.doc.shapes[1:])


@pytest.fixture
def grbl(win):  # noqa: F811
    d = new_device("grbl")
    d.link, d.width, d.height, d.grbl_home = "sim", 900, 600, False
    win.settings.devices[0] = d
    win.panel.load_devices(win.settings)
    win._device_changed()


@pytest.mark.sim
def test_print_and_cut_with_camera(dlg, win, qapp):  # noqa: F811
    print_and_cut(dlg, win, qapp)


def test_print_and_cut_on_grbl(grbl, dlg, win, qapp):  # noqa: F811
    print_and_cut(dlg, win, qapp)
    assert not win.machine._sim.overflow and win.machine._sim.burned_still < 1e-3


def print_and_cut(dlg, win, qapp):  # noqa: F811
    dev, doc = win.settings.device, win.canvas.doc
    sim = connect(qapp, win)
    dev.cam_delay, dev.cam_speed = 30, 1000
    dlg.read(True)
    assert "nie ma takich" in win.msgs[-1]
    dlg.insert()
    dlg.read(True)
    assert "włącz kamerę" in win.msgs[-1]
    dlg.lay_sheet()
    dlg.toggle()
    assert wait(qapp, lambda: dlg._size)
    true, tf = dlg.simcam.cam, dlg.sheet_tf

    def to(x, y):
        win.machine.goto(*dev.to_machine(x, y), 1000)
        assert wait(qapp, lambda: win.canvas.laser_pos and np.allclose(win.canvas.laser_pos, (x, y), atol=.01))
    dlg.read(True)
    assert "skalibruj" in win.msgs[-1]
    # 1. kalibracja nad pierwszym znacznikiem
    p = tf([win.vis.design[0]])[0]
    to(p[0] - true.dx + 4, p[1] - true.dy - 3)
    dlg.calibrate()
    idle(qapp, dlg)
    assert "skalibrowana" in dlg.msg.text(), dlg.msg.text()
    dlg.read(True)
    assert "offset" in win.msgs[-1]
    # 2. kółko próbne na pustym miejscu i pomiar offsetu
    to(380, 420)
    dlg.burn()
    assert "wypali kółko" in win.msgs[-1]
    assert wait(qapp, lambda: sim.jobs_done == 1 and not win.machine.busy and not win.machine.last["running"])
    to(380 - true.dx + 5, 420 - true.dy + 4)
    dlg.measure_offset()
    idle(qapp, dlg)
    assert (dev.cam_dx, dev.cam_dy) == pytest.approx((true.dx, true.dy), abs=0.08), dlg.msg.text()
    # 3. odczyt czterech znaczników
    to(p[0] - true.dx - 6, p[1] - true.dy + 3)
    dlg.read(True)
    idle(qapp, dlg)
    j = win.vis
    assert j.on and dlg.on.isChecked(), dlg.msg.text()
    assert j.fit.angle == pytest.approx(1.6, abs=0.05) and j.fit.max_error < 0.1
    # 4. cięcie trafia w wydrukowany prostokąt
    del sim.trace[:]
    win.msgs.clear()
    win.start_job()
    assert wait(qapp, lambda: sim.jobs_done == 2)
    assert not win.msgs
    a = np.array(sim.trace, float).reshape(-1, 2) / 1000
    cut = np.stack(dev.from_machine(a[:, 0], a[:, 1]), 1)
    want = tf([(300, 200), (460, 200), (460, 300), (300, 300)])
    for q in want:
        assert np.hypot(*(cut - q).T).min() < 0.12
    ring = np.vstack([want, want[:1]])
    assert max(v._seg_dist(ring, q) for q in cut) < 0.12
    assert len(cut) < 30                           # znaczniki nie zostały wycięte
    # 5. ponowne użycie tego samego odczytu wymaga potwierdzenia
    assert wait(qapp, lambda: not win.machine.busy and not win.machine.last["running"])
    win.make_job(True)
    assert "posłużył" in win.msgs[-1]
    # 6. korekta linii cięcia
    dlg.cx.setValue(0.5)
    dlg.cy.setValue(-0.25)
    fn, _ = win.placement()
    assert np.allclose(fn([(300, 200)])[0] - want[0], (0.5, -0.25), atol=0.12)
    dlg.cx.setValue(0)
    dlg.cy.setValue(0)
    # 7. następny arkusz: bez ustawiania kamery
    dlg.read(False)
    idle(qapp, dlg)
    assert win.vis.on and not win.vis.used, dlg.msg.text()
    # 8. zmiana projektu po odczycie unieważnia dopasowanie
    doc.shapes[2].transform(g.translate(3, 0))
    win.msgs.clear()
    assert win.make_job(True) is None and "zmieniły się" in win.msgs[-1]


@pytest.mark.sim
def test_scan_manual_and_stop(dlg, win, qapp):  # noqa: F811
    dev = win.settings.device
    sim = connect(qapp, win)
    dev.cam_delay, dev.cam_speed = 20, 1000
    dlg.insert()
    dlg.lay_sheet()
    dlg.toggle()
    assert wait(qapp, lambda: dlg._size)
    c = dlg.simcam.cam
    dev.head_cam, dev.head_cam_size, dev.cam_offset_ok = list(c.m), list(c.size), True
    dev.cam_dx, dev.cam_dy = c.dx, c.dy
    dlg.refresh()
    dlg.margin.setValue(25)                        # wydruk leży 13 mm od miejsca z projektu
    dlg.do_scan()
    idle(qapp, dlg)
    assert dlg.scan and win.canvas.camera is not None, dlg.msg.text()
    n = len(win.canvas.doc.shapes)
    dlg.contours()
    new = win.canvas.doc.shapes[n:]
    got = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in (s.bbox() for s in new) if abs(b[2] - b[0] - 6) < 0.6]
    for p in dlg.sheet_tf(win.vis.design):
        assert min(np.hypot(*(np.array(q) - p)) for q in got) < 0.4
    dlg.scan_image()
    assert win.canvas.doc.shapes[-1].kind == "image"
    dlg.clear_scan()
    # ręczne wskazanie środka na obrazie
    p = dlg.sheet_tf([win.vis.design[1]])[0]
    win.machine.goto(*dev.to_machine(p[0] - c.dx, p[1] - c.dy), 1000)
    assert wait(qapp, lambda: np.allclose(win.canvas.laser_pos, (p[0] - c.dx, p[1] - c.dy), atol=.01))
    dlg.t.selectRow(1)
    dlg._arm("mark")
    dlg._click(639.5, 359.5)
    assert win.vis.found[1] == pytest.approx(tuple(p), abs=0.05) and not win.vis.on
    # STOP w trakcie odczytu
    sim.speedup = 1.0
    dev.cam_speed = 30
    dlg.read(False)
    assert wait(qapp, lambda: sim.moving)
    win.stop_job()
    idle(qapp, dlg, 5)
    assert "Przerwano" in dlg.msg.text() and not win.vis.on
    assert wait(qapp, lambda: not sim.moving, 3)
