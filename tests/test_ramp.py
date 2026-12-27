"""Stożek do pieczątek: moc rosnąca od krawędzi wzoru."""
import numpy as np
import pytest
from shapely.geometry import LineString, Point

from laserpilot.core import geometry as g
from laserpilot.core.devices import Device, new_device
from laserpilot.core.model import Cut, Document, Shape
from laserpilot.core.planner import build_plan, estimate
from laserpilot.formats import lightburn as lb
from laserpilot.ruida import protocol as p
from laserpilot.ruida.rdfile import JobError, build_job


def stamp(frame=True, **k):
    """Ramka 40 x 20 mm, a w niej okrągła litera „O” o średnicy 10 mm z otworem 4 mm."""
    d = Document()
    d.shapes = [Shape.ellipse(40, 30, 5, 5), Shape.ellipse(40, 30, 2, 2)]
    if frame:
        d.shapes.insert(0, Shape.rect(20, 20, 40, 20))
    d.layer(0).cuts = [Cut(**{"mode": "fill", "min_power": 12, "max_power": 60, "interval": .1, "ramp": .8, **k})]
    return d


def samples(op):
    """(x, y, moc) w połowie każdego zapalonego odcinka."""
    out = []
    for r in op.rows:
        m = (r.e[1:] + r.e[:-1]) / 2
        q = np.column_stack((m, np.full(len(m), r.c), r.on))[np.asarray(r.on) > 0]
        out.append(q if op.kind == "hscan" else q[:, [1, 0, 2]])
    return np.vstack(out)


@pytest.mark.parametrize("angle,kind", [(0, "hscan"), (90, "vscan"), (180, "hscan")])
def test_power_follows_distance_from_the_letter(angle, kind):
    d = stamp(angle=angle)
    o, = build_plan(d).ops
    assert o.kind == kind and o.gray and o.power_scale == 1
    rings = [a for s in d.shapes for a, _ in g.flatten(s.path(), s.m, .01)]
    walls = [LineString(r) for r in rings if np.ptp(r[:, 0]) < 11]           # litera, bez ramki
    assert len(walls) == 2
    q = samples(o)
    dist = np.array([min(w.distance(Point(x, y)) for w in walls) for x, y, _ in q])
    want = 12 + 48 * np.minimum(dist / .8, 1)
    assert np.abs(q[:, 2] - want).max() < 48 * .13                          # najwyżej ok. 0,1 mm różnicy
    assert q[:, 2].min() < 18 and q[:, 2].max() == 60
    edge = q[(np.abs(q[:, 0] - 40) > 19.8) | (np.abs(q[:, 1] - 30) > 9.8)]
    assert len(edge) and (edge[:, 2] == 60).all()                           # ramka zostaje prosta


def test_same_area_as_without_ramp():
    a, b = (build_plan(stamp(ramp=v)).ops[0] for v in (.8, 0))
    assert not b.gray and len(a.rows) == len(b.rows)
    for x, y in zip(a.rows, b.rows):
        lit = lambda r: float(np.abs(np.diff(r.e))[np.asarray(r.on) > 0].sum())  # noqa: E731
        assert x.c == y.c and (x.e[0], x.e[-1]) == (y.e[0], y.e[-1]) and lit(x) == pytest.approx(lit(y))
    dev = Device()
    assert estimate(build_plan(stamp()), dev)["time"] == pytest.approx(estimate(build_plan(stamp(ramp=0)), dev)["time"], rel=.02)


def test_outer_edge_and_shape_power():
    q = samples(build_plan(stamp(ramp_outer=True)).ops[0])
    edge = q[np.abs(q[:, 0] - 40) > 19.95]
    assert len(edge) and edge[:, 2].max() < 20
    d = stamp()
    for s in d.shapes:
        s.power = 50
    o, = build_plan(d).ops
    assert samples(o)[:, 2].max() == 30 and o.power_scale == 1              # moc kształtu liczy się raz


def test_warns_when_ramp_cannot_work():
    for d, word in ((stamp(min_power=60), "takie same"), (stamp(angle=45), "0°")):
        pl = build_plan(d)
        assert word in " ".join(pl.warnings) and not pl.ops[0].gray
    d = Document()
    d.shapes = [Shape.rect(20, 20, 40, 20)]
    d.layer(0).cuts = [Cut(mode="fill", ramp=1, min_power=10, max_power=50)]
    pl = build_plan(d)
    assert "ramk" in " ".join(pl.warnings) and len(pl.ops) == 1 and not pl.ops[0].gray
    d.layer(0).cuts[0].ramp_outer = True
    pl = build_plan(d)
    assert not pl.warnings and pl.ops[0].gray
    assert build_plan(stamp()).warnings == []


def test_ruida_file():
    cmds = build_job(build_plan(stamp(z_offset=-3)), Device(link="sim", has_z=True, origin_right=False))
    pw = [p.dec_power(c[1:3]) for c in cmds if c[0] == 0xC7]
    assert len(set(pw)) > 10 and min(pw) >= 11.9 and max(pw) == pytest.approx(60, abs=.02)
    assert [p.dec35(c[2:7]) for c in cmds if c[:2] == b"\x80\x03"] == [-3000, 3000]


def test_grbl_and_gcc():
    from laserpilot.gcc import spirit
    from laserpilot.grbl import gcode
    dev = new_device("grbl")
    dev.link = "sim"
    t = b"\n".join(gcode.build_job(build_plan(stamp()), dev)).decode()
    s = {float(w[1:]) for ln in t.splitlines() for w in ln.split() if w[0] == "S" and w[1:].replace(".", "").isdigit()}
    s |= {float(x) for x in __import__("re").findall(r"S(\d+(?:\.\d+)?)", t)}
    s.discard(0)
    assert len(s) > 10 and min(s) >= .119 * dev.grbl_smax and max(s) == .6 * dev.grbl_smax
    with pytest.raises(JobError, match="stożek"):
        spirit.build_job(build_plan(stamp()), new_device("gcc"))


def test_lightburn_ramp():
    c, lost = lb._cut(lb._P({"rampLength": "1.5", "rampOuter": "1", "minPower": "3", "maxPower": "40"}), "Scan")
    assert (c.mode, c.ramp, c.ramp_outer, c.min_power) == ("fill", 1.5, True, 3) and "rampa" not in " ".join(lost)


def test_editor(qapp):
    from laserpilot.ui.layers import CutForm
    c = Cut(mode="fill")
    f = CutForm(c, False, Device())
    f.show()
    assert f.f["ramp"].isVisible() and not f.f["ramp_outer"].isEnabled()
    f.f["ramp"].setValue(.8)
    f.f["ramp_outer"].setChecked(True)
    assert (c.ramp, c.ramp_outer) == (.8, True) and f.f["ramp_outer"].isEnabled()
    f = CutForm(Cut(mode="fill"), False, new_device("gcc"))
    f.show()
    assert not f.f["ramp"].isVisible() and f.f["interval"].isVisible()
    f = CutForm(Cut(mode="fill"), False, new_device("grbl"))
    f.show()
    assert not f.f["min_power"].isVisible()
    f.f["ramp"].setValue(1)
    assert f.f["min_power"].isVisible()
    f = CutForm(Cut(mode="offset", ramp=1), False, Device())
    f.show()
    assert not f.f["ramp"].isVisible()
