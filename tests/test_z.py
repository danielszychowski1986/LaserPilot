"""Oś Z w trakcie zadania, lasery 1-4 i stały podgląd położenia głowicy."""
import time

import numpy as np
import pytest

from laserpilot import drivers
from laserpilot.core.devices import Device, new_device
from laserpilot.core.job import JobError, JobOptions, z_moves
from laserpilot.core.model import Cut, Document, Shape
from laserpilot.core.planner import build_plan, estimate
from laserpilot.grbl.simulator import GrblSim
from laserpilot.ruida import protocol as p
from laserpilot.ruida.rdfile import build_job, parse_rd
from laserpilot.ruida.simulator import SimMachine
from tests.test_ui import connect, wait, win  # noqa: F401


def doc(*cuts):
    d = Document()
    for i, c in enumerate(cuts):
        d.shapes.append(Shape.rect(20 + 40 * i, 20, 20, 10, layer=i))
        d.layer(i).cuts = [c]
    return d


def ruida(**k):
    return Device(**{"link": "sim", "has_z": True, "origin_right": False, **k})


def deltas(cmds):
    return [p.dec35(c[2:7]) for c in cmds if c[:2] == b"\x80\x03"]


def run(cmds):
    m = SimMachine(speedup=2000)
    m.run(b"".join(cmds))
    m._thread.join(20)
    return m


def test_z_steps_down_with_each_pass_and_returns():
    plan = build_plan(doc(Cut(passes=3, z_offset=1, z_step=2), Cut()))
    cmds = build_job(plan, ruida())
    assert deltas(cmds) == [1000, 2000, 2000, -5000]
    m = run(cmds)
    assert m.pos["z"] == 0
    assert [z for z, _ in m.beams] == [1000] * 4 + [3000] * 4 + [5000] * 4 + [0] * 4
    # ostatnia warstwa niżej: powrót dopiero po zakończeniu cięcia
    cmds = build_job(build_plan(doc(Cut(z_offset=-1.5))), ruida())
    assert deltas(cmds) == [-1500, 1500] and run(cmds).pos["z"] == 0


def test_same_envelope_as_lightburn():
    """Kolejność poleceń wokół ruchu Z jest taka, jak w pliku RD zapisanym przez LightBurna."""
    cmds = build_job(build_plan(doc(Cut(z_offset=1))), ruida(z_invert=True, z_speed=15))
    i = next(k for k, c in enumerate(cmds) if c[:2] == b"\x80\x03")
    assert b"".join(cmds[i - 7:i + 2]).hex(" ") == (
        "ca 01 05 c9 03 00 00 00 75 18 ca 01 00 ca 02 00 ca 01 30 ca 01 10 ca 03 03 "
        "80 03 0f 7f 7f 78 18 c9 03 00 00 00 75 18")


def test_laser_is_off_while_z_moves():
    cmds = build_job(build_plan(doc(Cut(passes=2, z_step=1), Cut(z_offset=2))), ruida())
    for i, c in enumerate(cmds):
        if c[:2] == b"\x80\x03":                 # po ruchu Z najpierw przejazd bez wiązki, dopiero potem cięcie
            after = [k for k in cmds[i:] if k[0] in (0x88, 0x89, 0x8A, 0x8B, 0xA8, 0xA9, 0xAA, 0xAB)]
            assert not after or after[0][0] == 0x88


@pytest.mark.parametrize("table,inv,sign", [(True, False, 1), (False, False, -1), (True, True, -1), (False, True, 1)])
def test_direction_follows_the_z_button(table, inv, sign):
    d = ruida(z_table=table, z_invert=inv)
    assert deltas(build_job(build_plan(doc(Cut(z_offset=2))), d))[0] == 2000 * sign


def test_limit_frame_and_machine_without_z():
    plan = build_plan(doc(Cut(passes=5, z_step=3)))
    with pytest.raises(JobError, match="12 mm"):
        build_job(plan, ruida())
    assert z_moves(plan, ruida(z_range=20)) == (0, 12)
    off = ruida(has_z=False)
    assert deltas(build_job(plan, off)) == [] and "wyłączona" in drivers.notes(plan, off)[0]
    assert "nie obsługuje" in drivers.notes(plan, new_device("gcc"))[0]
    assert deltas(build_job(plan, ruida(), JobOptions(moves_only=True))) == []
    t = "".join(drivers.notes(plan, ruida(z_range=20)))
    assert "stół" in t and "12 mm w górę i 0 mm w dół" in t
    t = "".join(drivers.notes(plan, ruida(z_range=20, z_table=False)))
    assert "głowica" in t and "0 mm w górę i 12 mm w dół" in t


def test_angle_per_pass_keeps_counting_passes():
    d = doc(Cut(mode="fill", interval=1, passes=3, angle_inc=30, z_step=1))
    assert deltas(build_job(build_plan(d), ruida())) == [1000, 1000, -2000]


def test_time_includes_z():
    d = doc(Cut(passes=2, z_step=5))
    a = estimate(build_plan(d), ruida(z_speed=1))["time"]
    assert a - estimate(build_plan(d), ruida(has_z=False))["time"] == pytest.approx(5, abs=.01)


def test_grbl_z():
    dev = new_device("grbl")
    dev.has_z = True
    out = b"".join(drivers.build_job(build_plan(doc(Cut(passes=2, z_step=1.5), Cut())), dev, JobOptions()))
    z = [t for t in out.decode().splitlines() if "Z" in t]
    assert z == ["G91G1Z-1.5S0F300", "G91G1Z1.5S0F300"]
    sim = GrblSim((400, 400), homing=True)
    sim.speedup = 500.0
    try:
        sim.write(b"$X\n")
        time.sleep(.05)
        for t in out.splitlines(True):           # po jednej linii, jak przy zwykłym wysyłaniu
            sim.write(t)
            end = time.monotonic() + 5
            while b"\n" in sim._rx and time.monotonic() < end:
                time.sleep(.001)
        end = time.monotonic() + 5
        while sim.moving and time.monotonic() < end:
            time.sleep(.005)
        assert sim.mpos[2] == pytest.approx(0) and sim.burned_still == 0
        assert np.allclose(sim.z_at, [0] * 4 + [-1.5] * 4 + [0] * 4)
    finally:
        sim.stop()


# ------------------------------------------------------------ lasery 1-4
def masks(cmds):
    return [c[2] for c in cmds if c[:2] == b"\xCA\x03"]


def test_each_laser_is_switched_on():
    d = doc(Cut(), Cut(laser1=False, laser2=True), Cut(laser2=True, laser3=True, laser4=True, max_power4=77))
    cmds = build_job(build_plan(d), Device(lasers=4))
    assert masks(cmds) == [1, 2, 15]
    assert [b for _, b in run(cmds).beams] == [1] * 4 + [2] * 4 + [15] * 4
    la = parse_rd(p.Swizzler(0x88).encode(b"".join(cmds))).layers
    assert [q.mask for q in la] == [1, 2, 15]
    assert (la[0].pmax, la[0].pmax2, la[1].pmax, la[1].pmax2) == (30, 0, 0, 30)
    assert la[2].pmax4 == pytest.approx(77, abs=.01)
    # maszyna z mniejszą liczbą laserów nie dostaje poleceń dla brakujących
    cmds = build_job(build_plan(doc(Cut(laser2=True, laser3=True))), Device(lasers=1))
    assert masks(cmds) == [1] and not any(c[:2] in (b"\xC6\x05", b"\xC6\x35") for c in cmds)
    with pytest.raises(JobError, match="laser"):
        build_job(build_plan(doc(Cut(laser1=False, laser2=True))), Device(lasers=1))


def test_gray_power_of_every_laser():
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.fromarray(np.tile(np.linspace(0, 255, 40).astype(np.uint8), (4, 1))).save(b, "PNG")
    d = Document()
    d.shapes = [Shape.image(b.getvalue(), 20, 2, 50, 50)]
    d.layer(0).cuts = [Cut(mode="image", dither="gray", interval=.5, min_power=10, max_power=50, laser2=True,
                           min_power2=20, max_power2=40, laser3=True, min_power3=5, max_power3=5)]
    cmds = build_job(build_plan(d), Device(lasers=3))
    pw = {k: [p.dec_power(c[1:3]) for c in cmds if c[0] == k] for k in (0xC7, 0xC0, 0xC2, 0xC3)}
    assert not pw[0xC3] and len(pw[0xC7]) == len(pw[0xC0]) == len(pw[0xC2]) > 10
    assert np.allclose(np.interp(pw[0xC7], [10, 50], [20, 40]), pw[0xC0], atol=.05)
    assert np.allclose(pw[0xC2], 5, atol=.05)


def test_old_profile_with_second_laser():
    assert Device.from_dict({"laser2": True}).lasers == 2 and Device.from_dict({}).lasers == 1


# ------------------------------------------------------------ okna
def test_editor_shows_only_what_the_machine_has(qapp):
    from laserpilot.ui.layers import CutForm
    c = Cut()
    f = CutForm(c, False, Device(has_z=True, lasers=3))
    f.show()
    assert f.f["z_offset"].isVisible() and {"laser3", "max_power3"} <= set(f.f) and "laser4" not in f.f
    f.f["laser3"].setChecked(True)
    f.f["min_power3"].setValue(3)
    f.f["passes"].setValue(3)
    f.f["z_step"].setValue(2.5)
    assert (c.laser3, c.min_power3, c.z_step) == (True, 3, 2.5)
    f = CutForm(Cut(), False, Device())
    f.show()
    assert not f.f["z_offset"].isVisible() and "laser1" not in f.f


@pytest.mark.sim
def test_position_is_always_shown(win, qapp):
    h = win.head
    assert "—" in h.axes["x"].text() and not h.axes["z"].isVisible()
    win.settings.device.has_z = True
    win._abilities()
    sim = connect(qapp, win)
    sim.pos.update(x=123_450, y=67_890, z=1_500)            # ruch strzałkami na panelu maszyny
    assert wait(qapp, lambda: h.axes["x"].text() == "X 123.45")
    assert h.isVisible() and h.axes["y"].text() == "Y 67.89" and h.axes["z"].text() == "Z 1.50"
    win.machine.disconnect_from()
    assert wait(qapp, lambda: "—" in h.axes["x"].text())


@pytest.mark.sim
def test_z_job_from_the_window_and_after_stop(win, qapp):
    d = win.settings.device
    d.has_z = True
    win._abilities()
    sim = connect(qapp, win)
    sim.pos["z"] = 5000
    assert wait(qapp, lambda: win.machine.last.get("z") == 5)
    win.add_shapes([Shape.rect(100, 100, 40, 40)])
    win.canvas.doc.layer(0).cuts[0].passes = 2
    win.canvas.doc.layer(0).cuts[0].z_step = 4
    win.start_job()
    assert any("4 mm w górę" in m for m in win.msgs)
    assert wait(qapp, lambda: sim.jobs_done == 1 and not win.machine.busy)
    assert sim.pos["z"] == 5000 and {z for z, _ in sim.beams} == {5000, 9000}
    sim.speedup = 20.0
    win.start_job()
    assert wait(qapp, lambda: sim.pos["z"] == 9000)
    win.stop_job()
    assert wait(qapp, lambda: not sim.running and win.machine.last.get("z") == 9 and not win.machine.last["running"])
    win.msgs.clear()
    sim.speedup = 200.0
    win.start_job()
    assert any("9.00 mm" in m and "5.00 mm" in m for m in win.msgs)
    assert wait(qapp, lambda: sim.jobs_done == 2)
