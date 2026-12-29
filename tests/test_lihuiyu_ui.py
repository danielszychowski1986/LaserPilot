"""Praca z M2 Nano z okna programu, na symulatorze."""
import time

import numpy as np
import pytest

from laserpilot.core.devices import Device, Settings, new_device
from laserpilot.core.model import Cut, Shape
from laserpilot.lihuiyu.codes import MIL


@pytest.fixture
def win(qapp, monkeypatch, tmp_path):
    from laserpilot.ui import control, main as m
    monkeypatch.setenv("LASERPILOT_HOME", str(tmp_path))
    st = Settings()
    st.devices, st.current = [Device(), new_device("m2")], 1
    st.devices[1].link = "sim"
    asked = []
    for mod in (m, control):
        monkeypatch.setattr(mod, "ask", lambda *a, **k: asked.append(a[2]) or True)
        monkeypatch.setattr(mod, "warn", lambda w, t, *a: asked.append(t))
    w = m.MainWindow(st)
    w.asked = asked
    w.canvas.doc.shapes = [Shape.rect(50, 60, 120, 80, 0, 0)]
    w.canvas.doc.layer(0).cuts[0].speed = 30
    w.canvas.doc_changed()
    yield w
    w.machine.shutdown()
    w.canvas.doc.dirty = False
    w.close()


def wait(qapp, cond, t=8.0):
    end = time.monotonic() + t
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


def idle(w):
    q = w.machine
    return not w.machine.busy and q._q.empty() and not q.last.get("moving") and not q.last.get("running")


def online(qapp, w, home=True):
    w.toggle_connection()
    assert wait(qapp, lambda: w.machine.is_connected and "alarm" in w.machine.last)
    s = w.machine._sim
    s.speedup, w.machine._link.slack = 40, 1 / 20
    if home:
        w.move_panel.home()
        assert wait(qapp, lambda: "x" in w.machine.last and idle(w))
    return s


def box(s):
    b = np.array(s.trace) / 1000
    return b[:, 0::2].min(), b[:, 1::2].min(), b[:, 0::2].max(), b[:, 1::2].max()


def test_job_needs_home_first(win, qapp):
    s = online(qapp, win, home=False)
    assert wait(qapp, lambda: "Zbazuj" in win.panel.state.text()) and "—" in win.head.axes["x"].text()
    win.start_job()
    assert "Zbazuj" in win.asked[-1] and not s.trace
    win.move_panel.home()
    assert wait(qapp, lambda: "x" in win.machine.last and idle(win))
    assert wait(qapp, lambda: win.head.axes["x"].text() == "X 0.00")
    n = len(win.asked)
    win.start_job()
    assert wait(qapp, lambda: s.jobs_done == 2 and idle(win)), win.asked      # bazowanie i zadanie
    assert box(s) == pytest.approx((50, 60, 170, 140), abs=0.03) and len(win.asked) == n
    assert s.cut_short == 0 and s.lost == 0
    assert win.panel.pause.isEnabled() and not win.panel.send.isEnabled()
    assert wait(qapp, lambda: "Gotowy" in win.panel.state.text() and "M2 Nano" in win.panel.state.text())


def test_pause_stop_and_home_again(win, qapp):
    s = online(qapp, win)
    s.speedup = 1
    win.start_job()
    assert wait(qapp, lambda: win.machine.last.get("running") and any(b[4] and b[7] for b in list(s.plan)))
    win.pause_job()
    assert wait(qapp, lambda: win.machine.last.get("paused") and s.paused)
    win.pause_job()
    assert wait(qapp, lambda: not s.paused)
    t = time.monotonic()
    win.stop_job()
    assert wait(qapp, lambda: not s.moving) and time.monotonic() - t < 0.5
    assert wait(qapp, lambda: idle(win) and win.machine.last["alarm"])
    assert wait(qapp, lambda: "Zbazuj" in win.panel.state.text()) and "x" not in win.machine.last
    win.start_job()
    assert "Zbazuj" in win.asked[-1]
    s.speedup = 40
    win.move_panel.home()
    assert wait(qapp, lambda: "x" in win.machine.last and idle(win))


def test_frame_jog_and_origin(win, qapp):
    s = online(qapp, win)
    win.move_panel.dist.setValue(50)
    win.move_panel.jog(1, 1)
    assert wait(qapp, lambda: idle(win) and win.machine.last["y"] == pytest.approx(50, abs=0.03))
    win.canvas.doc.start_from, win.canvas.doc.job_origin = "origin", (0, 0)
    win.start_job()
    assert "Ustaw Origin" in win.asked[-1]
    win.move_panel.origin()
    assert win.settings.device.grbl_origin == pytest.approx([50, 50], abs=0.03)
    seen = []
    win.machine.status.connect(lambda st: seen.append((st["x"], st["y"])) if "x" in st else None)
    win.frame_job(False)
    assert wait(qapp, lambda: len(seen) > 5 and idle(win)) and not s.trace
    assert np.max(seen, axis=0) == pytest.approx((170, 130), abs=0.03) and s.cut_short == 0
    win.start_job()
    assert wait(qapp, lambda: s.trace and idle(win))
    assert box(s) == pytest.approx((50, 50, 170, 130), abs=0.03)


def test_hand_placed_head(win, qapp):
    """Zwolnione silniki: głowica stoi, gdzie ją ustawiono ręką, a zadanie zaczyna się od tego miejsca."""
    s = online(qapp, win)
    win.move_panel.unlock()
    assert wait(qapp, lambda: win.machine.last.get("alarm") and idle(win))
    assert any(p.startswith(b"IS2P") for p in s.packets)
    win.canvas.doc.start_from, win.canvas.doc.job_origin = "current", (0, 0)
    win.frame_job(False)
    assert wait(qapp, lambda: s.jobs_done == 2 and idle(win)) and not s.trace
    win.start_job()
    assert wait(qapp, lambda: s.jobs_done == 3 and idle(win))
    x0, y0, x1, y1 = box(s)
    assert (x1 - x0, y1 - y0) == pytest.approx((120, 80), abs=0.03)


def test_interface(win, qapp):
    from laserpilot.ui import dialogs
    from laserpilot.ui.layers import CutForm
    d = win.settings.device
    assert "EGV" in win.acts["save_rd"].text() and "EGV" in win.panel.save.text()
    assert win.acts["pause"].isEnabled() and not win.acts["files"].isEnabled() and not win.acts["params"].isEnabled()
    assert win.layers.pmin.isHidden() and win.console.raw.isHidden() and "Zwolnij" in win.move_panel.unl.text()
    f = CutForm(Cut(), False, d)
    assert all(f.f[k].isHidden() for k in ("min_power", "ppi", "const_power", "air", "z_offset", "on_delay"))
    q = dialogs.DeviceDialog(win)
    assert all(q.f[k].isHidden() for k in ("port", "baud", "magic", "has_z", "z_table", "gcc_help", "frame_speed"))
    assert not any(q.f[k].isHidden() for k in ("board", "m2_power", "m2_jump", "m2_help"))
    q.f["board"].set("M3")
    q.f["m2_power"].set("pwm")
    q.f["m2_scale_x"].setValue(1.005)
    q.f["origin"].set("rt")
    q.l.setCurrentRow(0)                                 # pola M2 nie mogą trafić do profilu Ruidy
    q.accept()
    a, b = q.devs[1], q.devs[0]
    assert (a.board, a.m2_power, a.m2_scale_x, a.origin_right, a.m2_jump) == ("M3", "pwm", 1.005, True, True)
    assert (b.board, b.m2_power, b.kind) == ("M2", "knob", "ruida")


def test_save_egv(win, monkeypatch, tmp_path):
    from laserpilot.ui import main as m
    fn = tmp_path / "a.egv"
    monkeypatch.setattr(m.QFileDialog, "getSaveFileName", lambda *a: (str(fn), ""))
    win.save_rd()
    t = fn.read_bytes()
    assert t.startswith(b"Document type : LHYMICRO-GL file") and t.endswith(b"FNSE")


def test_simulated_camera_moves_head(win, qapp):
    s = online(qapp, win)
    out = []
    win.machine.script(lambda mv: (mv.goto(33.3, 44.4, 100), out.append(mv.pos())))
    assert wait(qapp, lambda: out and idle(win))
    assert out[0] == pytest.approx((33.3, 44.4), abs=MIL) and s.pos["x"] == pytest.approx(33300, abs=30)
