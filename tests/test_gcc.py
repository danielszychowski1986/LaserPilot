"""GCC LaserPro Spirit: zgodność z zapisami oryginalnego sterownika, symulator, kolejka Windows."""
import threading
import time

import numpy as np
import pytest

from laserpilot.core.devices import Device, Settings, new_device
from laserpilot.core.job import Aborted, JobError, JobOptions, LinkError
from laserpilot.core.model import Cut, Document, Layer, Shape
from laserpilot.core.planner import Op, Plan, build_plan
from laserpilot.gcc import port as gp
from laserpilot.gcc.decode import DecodeError, decode
from laserpilot.gcc.spirit import build_job, frame_job, job_name

U = 0.05                                 # jednostka PCL [mm]
REL = JobOptions("current", (0.0, 0.0), name="Untitled-1")


@pytest.fixture
def dev():
    return new_device("gcc")


def vec(*polys, **kw):
    kw = {"speed": 1524 * 0.048, "max_power": 100, "ppi": 200, **kw}
    return Op("vector", Cut(**kw), 0, (0, 0, 0), "C00", [np.array(q, float) for q in polys])


def job(dev, *ops, opt=REL) -> bytes:
    return b"".join(build_job(Plan(list(ops)), dev, opt))


# ------------------------------------------------------------ zapisy oryginalnego sterownika
def test_matches_original_driver_capture(dev):
    """Prostokąt wysłany przez sterownik GCC z Illustratora na Spirita LS (zapis publiczny)."""
    x, y, w, h = 2448 * U, 1567 * U, 4232 * U / 2, 2782 * U / 2
    out = job(dev, vec([[x, y], [x - w, y], [x - w, y - h], [x, y - h], [x, y]]))
    e = "\x1b"
    want = (f"{e}*t508R{e}&u508D{e}!r0N{e}%1A{e}!r48I{e}!r48K{e}!r1000P{e}*t508R{e}&u508D{e}*p2117A{e}*p1392B"
            f"{e}*p-2116C{e}*p-1391D{e}*p+2448E{e}*p+1567F{e}*p+2448X{e}*p+1567Y{e}!m0S{e}!s0S{e}*r1A{e}*rC"
            f"{e}%1B;PR;SP1;PD-4232,0;PD0,2782;PD4232,0;PD0,-2782;PU;ZS0;RS0;"
            f"{e}%1A{e}*p-2448X{e}*p-1567Y{e}*r1A{e}*rC{e}E{e}%-12345X").encode()
    assert out[out.index(b"\x1b*t508R"):] == want
    assert out.startswith(b"\x1b%-12345X\x1bE\x1b!r0A\x1b!m10NUntitled-1\x1b!v16R1111111111111111\x1b!v64I0200")


def test_matches_second_capture_with_inner_start(dev):
    """Nagłówek i powrót głowicy z drugiego opisanego zadania (Spirit GX): start wewnątrz ramki."""
    a = np.array([[441, 2771], [600, 2000], [441, 2771]]) * U
    b = np.array([[88, 3094], [7688, 3094], [7688, 94], [88, 3094], [88, 94]]) * U
    s = job(dev, vec(a, b))
    for part in (b"*p7601A", b"*p3001B", b"*p-353C", b"*p-2677D", b"*p+441E", b"*p+2771F", b"*p+441X",
                 b"*p+2771Y"):
        assert b"\x1b" + part in s
    assert b"\x1b%1A\x1b*p-88X\x1b*p-94Y\x1b*r1A\x1b*rC\x1bE\x1b%-12345X" in s


def test_absolute_start_has_table_offset(dev):
    """Tryb Home: punkt 3,75 / 5 mm na stole ma w zapisie 1075 / 100 jednostek."""
    s = job(dev, vec([[3.75, 5], [20, 30]]), opt=JobOptions())
    for part in (b"*p1075E", b"*p100F", b"*p1075X", b"*p100Y"):
        assert b"\x1b" + part in s
    j = decode(s)
    assert j.relative is False and np.allclose(j.lines[0].pts, [[53.75, 5], [70, 30]])


# ------------------------------------------------------------ geometria i pisaki
def test_geometry_round_trip(dev):
    rng = np.random.default_rng(3)
    polys = [rng.uniform(5, 400, (n, 2)) for n in (2, 9, 40)]
    ops = [vec(polys[0], speed=30, max_power=20), vec(polys[1], polys[2], speed=300, max_power=55, air=False)]
    for opt, head in ((JobOptions(), (0, 0)), (JobOptions("current", (100.0, 50.0)), (100, 50))):
        j = decode(job(dev, *ops, opt=opt), head)
        off = (dev.gcc_x0, 0) if opt.start_from == "absolute" else (0, 0)
        assert [q.pen for q in j.lines] == [1, 2, 2]
        for q, src in zip(j.lines, polys):
            assert np.abs(q.pts - off - src).max() < 0.0126
        b = np.vstack(polys)
        assert np.allclose(j.box[0], [*(b.min(0) + off), *(b.max(0) + off)], atol=0.11)
        if head != (0, 0):
            assert np.allclose(j.end, head, atol=0.051)            # głowica wraca na start
    assert (j.speed[0], j.power[0], j.speed[1], j.power[1]) == (20, 200, 197, 550)
    assert j.power[2:] == [0] * 14                                  # nieużywane pisaki nie strzelają
    assert j.flags[:3] == b"\x02\x00\x00"


def test_pens_keep_order_then_reuse(dev):
    line = [[1, 1], [9, 9]]
    a, b = dict(max_power=10), dict(max_power=20)
    assert [q.pen for q in decode(job(dev, *(vec(line, **k) for k in (a, a, b, a)))).lines] == [1, 1, 2, 3]
    many = [vec(line, **(a if i % 2 else b)) for i in range(40)]
    assert max(q.pen for q in decode(job(dev, *many)).lines) == 2
    with pytest.raises(JobError):
        job(dev, *(vec(line, max_power=i + 1) for i in range(17)))
    assert max(q.pen for q in decode(job(dev, *(vec(line, max_power=i + 1) for i in range(16)))).lines) == 16


def test_passes_and_moves(dev):
    o = vec([[10, 10], [20, 10]], [[30, 10], [40, 10]])
    o.passes = 3
    j = decode(job(dev, o))
    assert len(j.lines) == 6 and len(j.moves) == 5


def test_frame_never_fires(dev):
    j = decode(b"".join(frame_job((10, 20, 60, 90), dev, JobOptions("current", (10.0, 20.0)))))
    assert not j.lines and not j.rasters and set(j.power) == {0} and set(j.flags) == {0}
    assert np.allclose(j.bbox(), (0, 0, 50, 70), atol=0.03) and j.name == "RAMKA"


@pytest.mark.parametrize("change", ["origin", "rotary", "gray", "speed", "outside", "too_big"])
def test_refuses(dev, change):
    o, opt = vec([[10, 10], [20, 20]]), JobOptions()
    if change == "origin":
        opt = JobOptions("origin", (0, 0))
    elif change == "rotary":
        dev.rotary = True
    elif change == "gray":
        o.gray = True
    elif change == "speed":
        o.cut.speed = 0
    elif change == "outside":
        o.polys[0][1, 0] = dev.width + 1
    else:
        o.polys[0][1, 1], opt = 480, REL
    with pytest.raises(JobError):
        job(dev, o, opt=opt)


def test_empty_after_rounding_is_an_error(dev):
    with pytest.raises(JobError):
        job(dev, vec([[10, 10], [10.001, 10]]))


def test_job_name():
    assert job_name("Łódź ąę 1") == "Lodz ae 1" and job_name("日本") == "LaserPilot" and len(job_name("x" * 99)) == 30


# ------------------------------------------------------------ grawerowanie
def fill_doc(interval=0.1, mode="fill"):
    d = Document()
    d.shapes = [Shape.rect(20, 30, 40, 10, 0, 0), Shape.rect(70, 30, 5, 10, 0, 0)]
    d.layers[0] = Layer(0, [Cut(mode=mode, speed=300, max_power=40, interval=interval)])
    d.layer_order = [0]
    return d


def test_fill_as_lines_by_default(dev):
    j = decode(job(dev, *build_plan(fill_doc()).ops))
    assert not j.rasters and len(j.lines) == 200
    assert np.allclose(j.bbox(), (20, 30.05, 75, 39.95), atol=0.06)


def test_fill_as_raster(dev):
    dev.gcc_raster = True
    ops = build_plan(fill_doc()).ops
    cut = vec([[20, 30], [75, 40]], speed=30)
    s = job(dev, *ops, cut, opt=JobOptions())
    j = decode(s)
    r, = j.rasters
    assert (r.x - 50, r.y, r.pitch) == pytest.approx((20, 30.05, 0.1), abs=0.06)
    assert (r.speed, r.power) == (197, 400) and len(r.rows) == 100
    bits = np.unpackbits(np.frombuffer(b"".join(r.rows), np.uint8)).reshape(100, -1)
    assert bits.sum() == pytest.approx(100 * 450, rel=0.005)
    assert bits[50, :400].all() and not bits[50, 401:499].any() and bits[50, 501:549].all()
    assert len(j.lines) == 1 and np.allclose(j.lines[0].pts, [[70, 30], [125, 40]])   # wektor po rastrze na miejscu


def test_raster_limits(dev):
    dev.gcc_raster = True
    with pytest.raises(JobError):
        job(dev, *build_plan(fill_doc(0.13)).ops, opt=JobOptions())
    with pytest.raises(JobError):
        job(dev, *build_plan(fill_doc()).ops, opt=REL)
    a, b = build_plan(fill_doc()).ops, build_plan(fill_doc()).ops
    b[0].cut = Cut(mode="fill", speed=300, max_power=80)
    with pytest.raises(JobError):
        job(dev, *a, *b, opt=JobOptions())


def test_decoder_rejects_garbage(dev):
    s = job(dev, vec([[10, 10], [20, 20]]))
    for bad in (s[:-3], s.replace(b";PR;", b";"), s.replace(b"SP1;", b""), s.replace(b"!m0S", b"!q0S"),
                s.replace(b"PD", b"PX")):
        with pytest.raises((DecodeError, ValueError)):
            decode(bad)


# ------------------------------------------------------------ wysyłanie
class FakeSpool:
    """Zapisuje wywołania zamiast drukować; `stuck` udaje maszynę, która nie odbiera danych."""

    def __init__(self, stuck=False, fail=False):
        self.stuck, self.fail, self.data, self.log = stuck, fail, b"", []

    def open(self, name):
        if name != "GCC":
            raise LinkError("brak drukarki")
        self.log.append("open")
        return 1

    def close(self, h): self.log.append("close")

    def start(self, h, title): self.log.append(("start", title)); return 7

    def write(self, h, data):
        self.data += data
        return not self.fail

    def end(self, h): self.log.append("end"); return True

    def abort(self, h): self.log.append("abort")

    def waiting(self, h, job): return self.stuck

    def delete(self, h, job): self.log.append(("delete", job)); self.stuck = False


def test_printer_sends_everything():
    s = FakeSpool()
    data, seen = bytes(range(256)) * 200, []
    p = gp.PrinterPort("GCC", s)
    assert s.log == ["open", "close"] and not s.data           # samo połączenie niczego nie drukuje
    assert p.send(data, "PLIK", lambda a, b: seen.append((a, b)), threading.Event()) == ""
    assert s.data == data and seen[-1] == (len(data), len(data)) and ("start", "PLIK") in s.log
    assert s.log.count("open") == s.log.count("close")


def test_printer_errors_and_stop(monkeypatch):
    with pytest.raises(LinkError):
        gp.PrinterPort("Brother", FakeSpool())
    with pytest.raises(LinkError):
        gp.PrinterPort("", FakeSpool())
    s = FakeSpool(fail=True)
    with pytest.raises(LinkError):
        gp.PrinterPort("GCC", s).send(b"x", "t", lambda a, b: None, threading.Event())
    assert "abort" in s.log
    ev, s = threading.Event(), FakeSpool()
    ev.set()
    with pytest.raises(Aborted):
        gp.PrinterPort("GCC", s).send(b"x", "t", lambda a, b: None, ev)
    assert "abort" in s.log and not s.data
    ev, s = threading.Event(), FakeSpool(stuck=True)           # STOP, gdy zadanie czeka w kolejce
    threading.Timer(0.1, ev.set).start()
    with pytest.raises(Aborted):
        gp.PrinterPort("GCC", s).send(b"x", "t", lambda a, b: None, ev)
    assert ("delete", 7) in s.log
    monkeypatch.setattr(gp, "QUEUE_WAIT", 0.1)
    s = FakeSpool(stuck=True)
    p = gp.PrinterPort("GCC", s)
    assert "kolejce" in p.send(b"x", "t", lambda a, b: None, threading.Event())
    p.cancel()                                                 # STOP już po oddaniu zadania Windowsowi
    assert ("delete", 7) in s.log and p.job == 0


def test_lpt_port(tmp_path):
    for bad in ("", "COM3", "LPT1\\..\\x", "LPT12"):
        with pytest.raises(LinkError):
            gp.LptPort(bad)
    p = gp.LptPort("LPT1")
    p.path = str(tmp_path / "lpt")
    p.send(b"abc" * 1000, "t", lambda a, b: None, threading.Event())
    assert (tmp_path / "lpt").read_bytes() == b"abc" * 1000
    p.path = str(tmp_path / "nie" / "ma")
    with pytest.raises(LinkError):
        p.send(b"abc", "t", lambda a, b: None, threading.Event())


# ------------------------------------------------------------ program
@pytest.fixture
def win(qapp, monkeypatch, tmp_path):
    from laserpilot.ui import main as m
    monkeypatch.setenv("LASERPILOT_HOME", str(tmp_path))
    st = Settings()
    st.devices, st.current = [Device(), new_device("gcc")], 1
    st.devices[1].link = "sim"
    asked = []
    monkeypatch.setattr(m, "ask", lambda *a, **k: asked.append(a[1:]) or True)
    monkeypatch.setattr(m, "warn", lambda w, t: asked.append(("warn", t)))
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
        time.sleep(0.01)
    return False


def sent(w):
    link = w.machine._link
    return link.port.jobs if link else []


def test_program_sends_job_and_frame(win, qapp):
    log = []
    win.machine.log.connect(log.append)
    win.toggle_connection()
    assert wait(qapp, lambda: win.panel.start.isEnabled())
    assert not win.panel.pause.isEnabled() and not win.panel.files.isEnabled() and win.panel.stop.isEnabled()
    win.start_job()
    assert wait(qapp, lambda: len(sent(win)) == 1)
    j = sent(win)[0]
    assert np.allclose(j.bbox(), (100, 60, 220, 140), atol=0.03) and j.speed[0] == 20
    assert wait(qapp, lambda: "Start/Stop" in win.panel.state.text()) and any("Symulator odebrał" in t for t in log)
    assert wait(qapp, lambda: not win.machine.busy)          # w trakcie wysyłania program odmawia kolejnego zadania
    win.canvas.doc.start_from, win.canvas.doc.job_origin = "current", (1, 1)       # środek projektu = głowica
    win.frame_job(False)
    assert wait(qapp, lambda: len(sent(win)) == 2)
    j = sent(win)[1]
    assert not j.lines and np.allclose(j.bbox(), (-60, -40, 60, 40), atol=0.03)
    assert wait(qapp, lambda: not win.machine.busy)
    win.canvas.doc.start_from = "origin"
    win.start_job()
    assert win.asked[-1][0] == "warn" and len(sent(win)) == 2


def test_program_refuses_motion_and_explains_stop(win, qapp):
    log, err, done = [], [], []
    win.machine.log.connect(log.append)
    win.machine.error.connect(err.append)
    win.machine.done.connect(done.append)
    win.toggle_connection()
    assert wait(qapp, lambda: win.machine.is_connected)
    win.machine.jog(5, 0, 50)
    win.machine.script(lambda m: None)
    assert wait(qapp, lambda: len(err) == 2) and all("panelu" in t for t in err)
    win.stop_job()
    assert wait(qapp, lambda: any("Start/Stop" in t for t in log)) and "Zatrzymano" not in done


def test_switching_machine_changes_ui(win, qapp):
    keys = ("pause", "send", "files", "params", "vision", "pnc", "t_laser")
    assert not any(win.acts[k].isEnabled() for k in keys) and not win.move_panel.isEnabled()
    assert win.layers.speed.suffix() == " %" and win.layers.speed.value() == 2.0
    assert win.layers.pmin.isHidden() and win.layers.t.item(0, 3).text() == "2 / 30"
    win.pnc = {"on": True, ("d", 0): (0, 0), ("d", 1): (9, 0), ("m", 0): (50, 0), ("m", 1): (59, 0)}
    assert win.placement() == (None, "")                       # punkty zmierzone na innej maszynie
    win.select_device(0)
    assert all(win.acts[k].isEnabled() for k in keys) and win.move_panel.isEnabled()
    assert win.layers.speed.suffix() == " mm/s" and win.layers.speed.value() == 30
    assert not win.layers.pmin.isHidden() and win.placement()[0] is not None


def test_speed_is_not_rounded_by_opening_editor(win):
    from laserpilot.ui.layers import CutEditor
    la = win.canvas.doc.layer(0)
    d = CutEditor(win, la, False, False, win.settings.device)
    d.accept()
    assert d.layer.cuts[0].speed == 30                         # 1,97 %, na ekranie 2 %
    f = d.tabs.widget(0).f
    f["speed"].setValue(10)
    assert d.layer.cuts[0].speed == pytest.approx(152.4)
    assert f["ppi"].value() == 400 and f["min_power"].isHidden()
    win.layers.pmax.setValue(44)
    assert win.canvas.doc.layer(0).cuts[0].speed == 30 and win.canvas.doc.layer(0).cuts[0].max_power == 44


def test_new_printer_must_be_confirmed(win, qapp, monkeypatch):
    from laserpilot.ui import main as m
    opened = []
    monkeypatch.setattr("laserpilot.ui.machine.open_port", lambda d: opened.append(d.printer) or gp.SimPort(d))
    d = win.settings.device
    d.link, d.printer = "printer", "Brother"
    monkeypatch.setattr(m, "ask", lambda *a, **k: False)
    win.toggle_connection()
    assert not opened and not d.printer_ok
    monkeypatch.setattr(m, "ask", lambda *a, **k: True)
    win.toggle_connection()
    assert wait(qapp, lambda: win.machine.is_connected) and opened == ["Brother"] and d.printer_ok == "Brother"


def test_device_dialog(win):
    from laserpilot.ui.dialogs import DeviceDialog
    d = DeviceDialog(win)
    before = win.settings.devices[0]
    assert d.f["printer"].isHidden() and d.f["lpt"].isHidden() and d.f["magic"].isHidden()     # symulator
    d.f["link"].set("lpt")
    d._link_rows()
    d.f["lpt"].set("LPT2")
    d.f["gcc_x0"].setValue(12)
    assert not d.f["lpt"].isHidden()
    d.l.setCurrentRow(0)
    assert d.f["gcc_x0"].isHidden() and not d.f["magic"].isHidden()
    d.add("gcc")
    d.accept()
    assert d.devs[0] == before and d.devs[2].kind == "gcc" and not d.devs[2].origin_right
    assert (d.devs[1].port, d.devs[1].gcc_x0, d.devs[1].link) == ("LPT2", 12, "lpt")


def test_save_prn_and_material_test(win, monkeypatch, tmp_path):
    from laserpilot.ui import dialogs, main as m
    f = tmp_path / "a.prn"
    monkeypatch.setattr(m.QFileDialog, "getSaveFileName", lambda *a: (str(f), ""))
    win.save_rd()
    assert decode(f.read_bytes()).lines
    monkeypatch.setattr(dialogs.Form, "ask", lambda self: True)
    doc = dialogs.material_test(win)
    assert doc.layers[0].cuts[0].speed == pytest.approx(152.4) and doc.layers[0].name == "10 %"
    j = decode(job(win.settings.device, *build_plan(doc).ops, opt=JobOptions()))
    assert len({q.pen for q in j.lines}) == 16                 # 5 × 3 pola i opisy mieszczą się w tabeli
