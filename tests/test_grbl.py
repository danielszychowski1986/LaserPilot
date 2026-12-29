"""GRBL 1.1: G-code, przesyłanie z liczeniem bufora, STOP, alarmy, praca z okna programu."""
import json
import re
import socket
import threading
import time

import numpy as np
import pytest

from laserpilot import drivers
from laserpilot.core.devices import Device, Settings, adopt_grbl, from_lightburn, new_device
from laserpilot.core.job import Aborted, JobError, JobOptions, LinkError
from laserpilot.core.model import Cut, Document, Shape
from laserpilot.core.planner import Op, Plan, Row, build_plan
from laserpilot.grbl import link as gl
from laserpilot.grbl.gcode import MAX_RUN, build_job, bytes_per_second, frame_job
from laserpilot.grbl.link import GrblLink
from laserpilot.grbl.simulator import GrblSim, SimTransport

ABS = JobOptions("absolute")


@pytest.fixture
def dev():
    d = new_device("grbl")
    d.link = "sim"
    return d


def vec(*polys, **kw):
    kw = {"speed": 20, "max_power": 40, "air": False, **kw}
    return Op("vector", Cut(**kw), 0, (0, 0, 0), "C00", [np.array(q, float) for q in polys])


def rows(kind="hscan", gray=False, on=((1, 0, 1),), e=(100, 110, 120, 130), step=1.0, **kw):
    kw = {"speed": 100, "max_power": 50, "air": False, "mode": "fill", **kw}
    out = [Row(200 + i * step, np.array(e if i % 2 == 0 else e[::-1], float), np.array(o, float))
           for i, o in enumerate(on)]
    return Op(kind, Cut(**kw), 1, (0, 0, 0), "C01", rows=out, gray=gray)


def text(dev, *ops, opt=ABS):
    return b"".join(build_job(Plan(list(ops)), dev, opt)).decode()


def run(dev, *ops, opt=ABS, **sim):
    """Wykonuje zadanie w symulatorze i zwraca go."""
    s = GrblSim((dev.width, dev.height), 200, homing=False, **sim)
    link = GrblLink(SimTransport(s), dev)
    link.handshake()
    try:
        link.stream(build_job(Plan(list(ops)), dev, opt))
    finally:
        s.stop()
    return s


SQ = [[50, 60], [80, 60], [80, 80], [50, 80], [50, 60]]


# ------------------------------------------------------------ G-code
def test_square_is_exact(dev):
    assert text(dev, vec(SQ)).split() == [
        "G21G90G17G94G54", "M5S0", "M4S0", "G0X50Y340", "G1X80S400F1200", "Y320", "X50", "Y340", "M5S0", "M2"]


def test_constant_power_and_delays(dev):
    t = text(dev, vec(SQ, const_power=True, on_delay=250, off_delay=100)).split()
    assert t[2:6] == ["M3S0", "G0X50Y340", "G1S400F1200", "G4P0.25"]
    assert t[-4:] == ["G4P0.1", "S0", "M5S0", "M2"]
    assert "G4" not in text(dev, vec(SQ, on_delay=250))          # przy M4 postój i tak wyłącza laser


def test_travel_always_has_zero_power(dev):
    """Nawet przy $32=0 przejazdy nie mogą wypalać."""
    s = run(dev, vec(SQ, [[200, 200], [210, 200]]), rows(on=((1, 0, 1), (1, 1, 0))), laser=False)
    travel = [m for m in s.moves if m[5] > 20000]
    assert travel and all(m[4] == 0 for m in travel)


@pytest.mark.parametrize("const", (False, True))
def test_every_job_ends_with_laser_off(dev, const):
    s = run(dev, vec(SQ, SQ, const_power=const, passes=2))
    assert s.spin == 5 and s.burned_still < 1e-3 and not s.overflow and s.jobs_done == 1


def test_air_on_only_where_wanted(dev):
    t = text(dev, vec(SQ, air=True), vec(SQ, air=False), vec(SQ, air=True))
    assert re.findall(r"M[789]\b", t) == ["M8", "M9", "M8", "M9"]
    dev.grbl_air = ""
    assert not re.findall(r"M[789]\b", text(dev, vec(SQ, air=True)))


def test_power_scale(dev):
    dev.grbl_smax = 255
    assert "S102F" in text(dev, vec(SQ))
    assert "S1F" in text(dev, vec(SQ, max_power=0.01)) and not re.search("S[1-9]", text(dev, vec(SQ, max_power=0)))
    assert "S255F" in text(dev, vec(SQ, max_power=140))


def test_scan_runs_up_outside_the_pattern(dev):
    s = run(dev, rows(on=((1, 0, 1), (1, 1, 1)), speed=100))
    burned = np.array(s.trace) / 1000
    assert burned[:, [0, 2]].min() == 100 and burned[:, [0, 2]].max() == 130
    assert sorted(map(tuple, burned.round(3).tolist())) == [(100, 200, 110, 200), (120, 200, 130, 200), (130, 199, 100, 199)]
    dark = [m for m in s.moves if m[4] == 0 and m[5] <= 6000 + 1]
    assert {round(abs(m[2] - m[0]), 3) for m in dark} == {5, 10}       # v²/2a = 5 mm rozbiegu i przerwa we wzorze


def test_run_up_is_limited_and_stays_on_table(dev):
    a = [m for m in run(dev, rows(e=(3, 10, 20, 390), speed=400)).moves]
    x = np.array([(m[0], m[2]) for m in a])
    assert x.min() == 0 and x.max() == 400
    a = run(dev, rows(speed=400), opt=ABS).moves
    assert min(m[2] for m in a) == 100 - MAX_RUN


def test_pattern_outside_known_table_is_not_shortened(dev):
    """Tryb względny: wzór przy krawędzi zostaje cały, tylko rozbieg się skraca."""
    opt = JobOptions("current", (100, 200), at=(2.0, 50.0))
    s = run(dev, rows(speed=100), opt=opt)
    b = np.array(s.trace) / 1000
    assert (b[:, 0].min(), b[:, 2].max()) == (2, 32) and min(m[2] for m in s.moves) == 0


def test_vertical_scan_and_gray(dev):
    s = run(dev, rows("vscan", gray=True, on=((10, 20, 40),)))
    b = np.array(s.trace) / 1000
    assert s.power == [100, 200, 400] and b[:, 0].tolist() == [200] * 3
    assert b[0, 1] == 300 and b[-1, 3] == 270


def test_bidirectional_offset(dev):
    dev.scan_offsets = [[100, 0.4]]
    b = np.array(run(dev, rows(on=((1, 1, 1), (1, 1, 1)))).trace) / 1000
    assert (b[0, 0], b[-1, 2]) == (100.2, 99.8)


def test_empty_rows_are_skipped(dev):
    assert text(dev, rows(on=((0, 0, 0), (1, 0, 0)))).count("Y") == 1


def test_start_from_current_and_return(dev):
    opt = JobOptions("current", (50, 60), at=(100.0, 100.0))
    s = run(dev, vec(SQ), opt=opt)
    b = np.array(s.trace) / 1000
    assert (b[:, 0].min(), b[:, 0].max(), b[:, 1].min(), b[:, 1].max()) == (100, 130, 80, 100)
    assert s.pos == {"x": 100000, "y": 100000}


def test_file_without_position_uses_head_as_start(dev):
    t = text(dev, vec(SQ), opt=JobOptions("current", (50, 60)))
    assert "G92X0Y0" in t and "G0" in t and t.split()[-2:] == ["G92.1", "M2"] and "X30S400F1200" in t


def test_frame_never_fires(dev):
    s = GrblSim((400, 400), 200, homing=False)
    link = GrblLink(SimTransport(s), dev)
    link.handshake()
    link.stream(frame_job((50, 60, 80, 80), dev, JobOptions("current", (50, 60), at=(10.0, 100.0))))
    s.stop()
    assert not s.trace and len(s.moves) >= 4 and s.spin == 5


def test_machine_with_negative_coordinates(dev):
    dev.grbl_x0 = dev.grbl_y0 = -400.0
    s = run(dev, vec(SQ), negative=True, wco=(0.0, 0.0, 0.0))
    b = np.array(s.trace) / 1000
    assert (b[:, 0].min(), b[:, 1].max()) == (50, 340)


def test_refuses(dev):
    with pytest.raises(JobError, match="poza pole"):
        text(dev, vec([[390, 10], [410, 10]]))
    with pytest.raises(JobError, match="Brak element"):
        build_job(Plan([]), dev, ABS)
    with pytest.raises(JobError, match="prędkość"):
        text(dev, vec(SQ, speed=0))


def test_rotary_scales_axis(dev):
    dev.rotary, dev.rotary_axis, dev.rotary_mm_per_rev, dev.rotary_diameter = True, "y", 100.0, 50.0
    b = np.array(run(dev, vec([[50, 380], [80, 380], [80, 390]])).trace) / 1000
    assert b[-1, 1] - b[-1, 3] == pytest.approx(10 * 100 / (np.pi * 50), abs=0.01)


def test_lines_fit_controller_limit(dev):
    doc = Document()
    doc.shapes = [Shape.ellipse(200, 200, 90.123, 77.777, 0), Shape.rect(20, 20, 60, 40, 0, 1)]
    doc.layer(1).cuts[0].mode = "fill"
    job = build_job(build_plan(doc), dev, ABS)
    assert max(map(len, job)) < 80 and all(a.endswith(b"\n") for a in job)


# ------------------------------------------------------------ połączenie
def connect(dev, speed=200.0, **kw):
    s = GrblSim((dev.width, dev.height), speed, **{"homing": False, **kw})
    link = GrblLink(SimTransport(s), dev)
    return s, link, link.handshake()


def test_handshake_and_settings(dev):
    s, link, info = connect(dev)
    assert info["model"] == "GRBL 1.1h" and info["laser_mode"] and info["settings"][30] == 1000 and link.rx == 127
    assert info["bed"] is None                                  # bez bazowania i granic $130 bywa przypadkowe
    assert connect(dev, homing=True)[2]["bed"] == (400, 400)
    assert not connect(dev, laser=False)[2]["laser_mode"]


def test_old_grbl_is_refused(dev, monkeypatch):
    s = GrblSim(homing=False)
    monkeypatch.setattr(s, "_dollar", lambda t: s._say("[VER:0.9j.20160316:]") or "ok")
    s._tx.clear()
    with pytest.raises(LinkError, match="1.1"):
        GrblLink(SimTransport(s), dev).handshake()


def test_silent_port(dev, monkeypatch):
    class Dead:
        name, boots = "x", False

        def write(self, d): pass

        def read(self, t):
            time.sleep(min(t, 0.02))
            return b""
    with pytest.raises(LinkError, match="nie odpowiada"):
        GrblLink(Dead(), dev).handshake()


def test_moves_and_position(dev):
    s, link, _ = connect(dev, homing=True)
    with pytest.raises(LinkError, match="alarm"):
        link.jog_abs(10, 10, 50)
    link.home()
    link.jog_abs(100, 50, 100)
    link.jog_rel(-10, 5, 100)
    end = time.monotonic() + 5
    while link.status()["moving"] and time.monotonic() < end:
        time.sleep(0.01)
    assert (link.report()["x"], link.report()["y"]) == pytest.approx((90, 55))
    assert not s.trace and link.corner_guess() is None


def test_negative_machine_corner(dev):
    s, link, _ = connect(dev, homing=True, negative=True)
    link.home()
    link.status()
    assert link.corner_guess() == (-400, -400)
    dev.grbl_x0 = dev.grbl_y0 = -400.0
    assert link.corner_guess() is None and link.report()["x"] == pytest.approx(1)


def big(n=400):
    a = np.linspace(0, 2 * np.pi, n)
    return vec(np.stack([200 + 90 * np.cos(a), 200 + 90 * np.sin(a)], 1), speed=50)


def test_buffer_is_full_but_never_overflows(dev):
    s, link, _ = connect(dev)
    used, w = [], s.write
    s.write = lambda d: (w(d), used.append(len(s._rx)))
    seen = []
    link.stream(build_job(Plan([big()]), dev, ABS), lambda a, b: seen.append((a, b)))
    assert not s.overflow and 90 < max(used) <= 128 and seen[-1][0] == seen[-1][1]
    assert len(s.trace) == 399


def test_stop_keeps_position_and_kills_laser(dev):
    s, link, _ = connect(dev, 1.0)
    ab = threading.Event()
    threading.Timer(0.4, lambda: (link.halt(), ab.set())).start()
    t = time.monotonic()
    with pytest.raises(Aborted):
        link.stream(build_job(Plan([big()]), dev, ABS), None, ab)
    assert time.monotonic() - t < 1.5 and s.state == "Idle" and s.spin == 5 and not s.plan and s.jobs_done == 0
    n = len(s.trace)
    time.sleep(0.1)
    assert len(s.trace) == n and link.status()["x"] == pytest.approx(s.pos["x"] / 1000, abs=0.01)


def test_pause_and_resume_while_streaming(dev):
    s, link, _ = connect(dev, 1.0)
    states, ab = [], threading.Event()
    th = threading.Thread(target=lambda: link.stream(build_job(Plan([big(60)]), dev, ABS), None, ab,
                                                     lambda st: states.append(st)))
    th.start()
    time.sleep(0.3)
    link.pause()
    time.sleep(0.5)
    at = list(s.mpos)
    time.sleep(0.2)
    assert s.mpos == at and states[-1]["paused"] and states[-1]["running"]
    s.speedup = 200
    link.resume()
    th.join(8)
    assert not th.is_alive() and s.jobs_done == 1


@pytest.mark.parametrize("bad, why", (("alarm", "krańcówka"), ("error", "linia 5: G5X1"), ("reboot", "ponownie")))
def test_job_failure_stops_machine(dev, bad, why):
    s, link, _ = connect(dev, 20.0)
    job = build_job(Plan([big()]), dev, ABS)
    if bad == "alarm":
        s.fail_line = len(s.lines) + 30
    elif bad == "error":
        job.insert(4, b"G5X1\n")
    else:
        threading.Timer(0.2, lambda: s._say("Grbl 1.1h ['$' for help]")).start()
    with pytest.raises(LinkError, match=why):
        link.stream(job)
    assert not s.plan and s.spin == 5 and s.jobs_done == 0 and not link.streaming


def test_lost_connection_is_noticed(dev, monkeypatch):
    s, link, _ = connect(dev, 1.0)
    monkeypatch.setattr(gl, "SILENCE", 0.3)
    link.t.read = lambda t: time.sleep(min(t, 0.02)) or b""
    with pytest.raises(LinkError, match="przestał odpowiadać"):
        link.stream(build_job(Plan([big()]), dev, ABS))
    assert s.state.startswith(("Idle", "Alarm")) and s.spin == 5      # STOP poszedł mimo braku odpowiedzi


def test_tcp_board(dev):
    """Płytka Wi-Fi: to samo przez gniazdo TCP."""
    s = GrblSim(speedup=200, homing=False)
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        c, _ = srv.accept()
        c.settimeout(0.01)
        with c:
            while s._run:
                try:
                    d = c.recv(1024)
                    if not d:
                        return
                    s.write(d)
                except TimeoutError:
                    pass
                if a := s.read(0.001):
                    c.sendall(a)
    threading.Thread(target=serve, daemon=True).start()
    dev.link, dev.host, dev.tcp_port = "tcp", "127.0.0.1", srv.getsockname()[1]
    link = GrblLink(gl.open_transport(dev), dev)
    assert link.handshake()["transport"] == "TCP 127.0.0.1"
    link.stream(build_job(Plan([vec(SQ)]), dev, ABS))
    link.close()
    srv.close()
    s.stop()
    assert s.jobs_done == 1 and len(s.trace) == 4


def test_usb_opening(dev, monkeypatch):
    import serial
    got = {}

    def fake(port, baud, **kw):
        got.update(port=port, baud=baud, **kw)
        return Fake()

    class Fake:
        data, asked, in_waiting = [b"", b"ok", b"\r\n"], [], 0

        def read(self, n):
            self.asked.append(n)
            return self.data.pop(0) if self.data else b""

        def __setattr__(self, k, v):                   # zmiana timeout w trakcie pracy przestawia cały port
            raise AssertionError(k)
    monkeypatch.setattr(serial, "Serial", fake)
    dev.link, dev.port, dev.baud = "usb", "COM77", 250000
    t = gl.open_transport(dev)
    assert t.name == "USB COM77" and (t.read(1), t.read(1), t.read(0.01)) == (b"ok", b"\r\n", b"")
    assert got["baud"] == 250000 and not got.get("rtscts") and not got.get("dsrdtr")
    dev.port = ""
    from serial.tools import list_ports
    two = [type("P", (), {"device": f"COM{i}", "vid": 0x1A86})() for i in (3, 4)]
    for ports, text in (([], "Zainstaluj sterownik lasera"), (two, "Wybierz port COM")):
        monkeypatch.setattr(list_ports, "comports", lambda p=ports: p)
        with pytest.raises(LinkError, match=text):
            gl.open_transport(dev)


# ------------------------------------------------------------ profil
def test_adopts_controller_settings(dev):
    msg = adopt_grbl(dev, {30: 255, 22: 0, 110: 6000, 111: 3000, 120: 500, 121: 400})
    assert (dev.grbl_smax, dev.grbl_home, dev.grbl_vmax, dev.acc_scan) == (255, False, 50, 400) and len(msg) == 2
    assert adopt_grbl(dev, {30: 255, 22: 0}) == []


def test_warnings(dev):
    dev.link, dev.grbl_vmax = "usb", 100.0
    fast = rows(gray=True, on=(tuple(range(5, 95)),), e=np.linspace(0, 9, 91), speed=300)
    n = drivers.notes(Plan([fast]), dev)
    assert len(n) == 2 and "100 mm/s" in n[0] and "115200" in n[1]
    assert bytes_per_second(Plan([fast]), dev) > 30000 and not drivers.notes(Plan([vec(SQ)]), dev)


def test_lightburn_grbl_profile():
    d, notes = from_lightburn({"DisplayName": "Dioda", "Name": "GRBL", "Width": 410, "Height": 400, "MirrorX": False,
                               "MirrorY": False, "Type": "Serial", "S_Value_Max": 255})
    assert (d.kind, d.width, d.origin_front, d.origin_right, d.link, d.grbl_smax) == ("grbl", 410, True, False, "usb", 255)
    assert any("COM" in t for t in notes)


# ------------------------------------------------------------ program
@pytest.fixture
def win(qapp, monkeypatch, tmp_path):
    from laserpilot.ui import control, main as m
    monkeypatch.setenv("LASERPILOT_HOME", str(tmp_path))
    st = Settings()
    st.devices, st.current = [Device(), new_device("grbl")], 1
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


def online(qapp, w, home=True):
    w.toggle_connection()
    assert wait(qapp, lambda: w.machine.is_connected and "x" in w.machine.last)
    s = w.machine._sim
    s.speedup = 200
    if home:
        w.move_panel.home()
        assert wait(qapp, lambda: w.machine.last.get("raw") == "Idle" and not w.machine.busy)
    return s


def idle(w):
    return not w.machine.busy and w.machine.last.get("raw") == "Idle"


def test_program_runs_job(win, qapp):
    s = online(qapp, win, home=False)
    assert wait(qapp, lambda: "Zablokowana" in win.panel.state.text())
    errors = []
    win.machine.error.connect(errors.append)
    win.start_job()
    assert wait(qapp, lambda: errors) and "zbazuj" in errors[0] and not s.moves
    win.move_panel.home()
    assert wait(qapp, lambda: idle(win))
    assert not win.panel.send.isEnabled() and win.panel.pause.isEnabled()
    win.start_job()
    assert wait(qapp, lambda: s.jobs_done == 1 and idle(win))
    b = np.array(s.trace) / 1000
    assert (b[:, 0].min(), b[:, 0].max(), b[:, 1].min(), b[:, 1].max()) == (50, 170, 260, 340)
    assert s.settings[30] == 1000 and set(s.power) == {round(win.canvas.doc.layer(0).cuts[0].max_power * 10)}


def test_program_stop_and_pause(win, qapp):
    s = online(qapp, win)
    s.speedup = 1
    win.start_job()
    assert wait(qapp, lambda: win.machine.last.get("running") and s.state == "Run")
    win.pause_job()
    assert wait(qapp, lambda: win.machine.last.get("paused")) and s.state.startswith("Hold")
    win.pause_job()
    assert wait(qapp, lambda: s.state == "Run")
    t = time.monotonic()
    win.stop_job()
    assert wait(qapp, lambda: not s.moving and not s.plan) and time.monotonic() - t < 0.5
    assert wait(qapp, lambda: idle(win)) and s.spin == 5 and s.jobs_done == 0


def test_program_frame_jog_and_origin(win, qapp):
    s = online(qapp, win)
    win.move_panel.dist.setValue(50)
    win.move_panel.jog(1, -1)                                   # w prawo i do tyłu: Y rośnie
    assert wait(qapp, lambda: idle(win) and win.machine.last["y"] == pytest.approx(50))
    win.canvas.doc.start_from = "origin"
    win.start_job()
    assert "Ustaw Origin" in win.asked[-1]
    win.move_panel.origin()
    assert win.settings.device.grbl_origin == pytest.approx([50, 50])
    win.canvas.doc.job_origin = (0, 2)                          # przedni lewy róg projektu
    win.frame_job(False)
    assert wait(qapp, lambda: len(s.moves) >= 5 and idle(win))
    q = np.array(s.moves)
    assert (q[:, 2].max(), q[:, 3].max()) == pytest.approx((170, 130)) and not s.trace
    win.start_job()
    assert wait(qapp, lambda: s.jobs_done == 1 and idle(win))
    b = np.array(s.trace) / 1000
    assert (b[:, 0].min(), b[:, 1].min(), b[:, 0].max()) == pytest.approx((50, 50, 170))


def test_stale_position_never_starts(win, qapp):
    """Zadanie od bieżącej pozycji nie może ruszyć z miejsca, z którego głowica już odjechała."""
    s = online(qapp, win)
    errors = []
    win.machine.error.connect(errors.append)
    win.canvas.doc.start_from, win.canvas.doc.job_origin = "current", (0, 2)
    win.machine.jog(30, 20, 100)
    win.start_job()
    assert wait(qapp, lambda: errors) and "zmieniła położenie" in errors[0] and not s.trace


def test_laser_mode_offer_and_negative_corner(win, qapp, monkeypatch):
    from laserpilot.ui import machine as mm
    monkeypatch.setattr(mm, "GrblSim", lambda bed, homing: GrblSim(bed, 200, homing=homing, laser=False, negative=True))
    s = online(qapp, win)
    assert wait(qapp, lambda: s.settings[32] == 1) and any("$32=0" in t for t in win.asked)
    assert wait(qapp, lambda: win.settings.device.grbl_x0 == -400) and any("przeciwległego" in t for t in win.asked)
    win.start_job()
    assert wait(qapp, lambda: s.jobs_done == 1)
    assert (np.array(s.trace)[:, 0].min(), np.array(s.trace)[:, 1].max()) == (50000, 340000)


def test_settings_dialog(win, qapp, monkeypatch, tmp_path):
    from laserpilot.ui import control
    s = online(qapp, win)
    d = control.ParamsDialog(win)
    assert wait(qapp, lambda: d.raw and not win.machine.busy)
    f = tmp_path / "k.json"
    monkeypatch.setattr(control.QFileDialog, "getSaveFileName", lambda *a: (str(f), ""))
    monkeypatch.setattr(control.QFileDialog, "getOpenFileName", lambda *a: (str(f), ""))
    d.backup()
    assert json.loads(f.read_text(encoding="utf-8"))["$30"]["surowa"] == 1000000
    r = next(i for i, q in enumerate(d.rows) if q.addr == 120)
    d.unlock.setChecked(True)
    d.t.item(r, 2).setText("1234,5")
    d.write()
    assert wait(qapp, lambda: s.settings[120] == 1234.5)
    assert wait(qapp, lambda: d.raw[120] == 1234500)
    d.restore()
    assert d.edits == {120: 2000000}
    f.write_text('{"0x0020": {"surowa": 1}}', encoding="utf-8")     # kopia z Ruidy nie może trafić do GRBL
    d.restore()
    assert "nie jest prawid" in win.asked[-1] and d.edits == {120: 2000000}
    d.close()


def test_console_text(win, qapp):
    online(qapp, win)
    win.console.raw_on.setChecked(True)
    for t, want in (("$I", "VER:1.1h"), ("?", "Idle"), ("$X", "<- ok")):
        win.console.raw.setText(t)
        win.console._raw()
        assert wait(qapp, lambda: want in win.console.out.toPlainText() and not win.machine.busy), t


def test_interface_for_grbl(win, qapp):
    from laserpilot.ui import dialogs
    from laserpilot.ui.layers import CutForm
    d = win.settings.device
    assert "G-code" in win.acts["save_rd"].text() and win.acts["params"].isEnabled() and not win.acts["files"].isEnabled()
    assert not win.move_panel.unl.isHidden() and win.layers.pmin.isHidden()
    f = CutForm(Cut(), False, d)
    assert not f.f["const_power"].isHidden() and not f.f["on_delay"].isEnabled() and f.f["ppi"].isHidden()
    f.f["const_power"].setChecked(True)
    assert f.cut.const_power and f.f["on_delay"].isEnabled()
    q = dialogs.DeviceDialog(win)
    assert not q.f["baud"].isHidden() or q.f["link"].key() == "sim"
    q.f["link"].set("tcp")
    q._link_rows()
    assert not q.f["host"].isHidden() and q.f["baud"].isHidden() and q.f["magic"].isHidden()
    q.f["grbl_smax"].setValue(255)
    q.accept()
    assert (q.devs[1].link, q.devs[1].grbl_smax, q.devs[1].grbl_air, q.devs[1].magic) == ("tcp", 255, "M8", -1)


def test_save_gcode(win, monkeypatch, tmp_path):
    from laserpilot.ui import main as m
    fn = tmp_path / "a.gcode"
    monkeypatch.setattr(m.QFileDialog, "getSaveFileName", lambda *a: (str(fn), ""))
    win.save_rd()
    t = fn.read_text()
    assert t.startswith("G21G90") and t.endswith("M2\n") and "G0X50Y260\nG1Y340S300F1800" in t


def test_camera_burn_uses_grbl(win, qapp):
    """Kalibracja kamery wypala kółko właściwym językiem sterownika."""
    from laserpilot.ui import vision
    assert vision.build_job is drivers.build_job
