import io
import math

import numpy as np
import pytest
from PIL import Image

from laserpilot.core import geometry as g, raster
from laserpilot.core.devices import Device
from laserpilot.core.model import Cut, Document, Shape
from laserpilot.core.planner import build_plan, estimate, scanlines
from laserpilot.ruida import protocol as p
from laserpilot.ruida.rdfile import JobError, JobOptions, build_job, frame_job, parse_rd


def dev(**k):
    return Device(**{"link": "sim", **k})


def encode(cmds, magic=0x88):
    return p.Swizzler(magic).encode(b"".join(cmds))


def png(arr):
    b = io.BytesIO(); Image.fromarray(arr.astype(np.uint8)).save(b, "PNG"); return b.getvalue()


def doc_with(*shapes, **cut):
    d = Document(); d.shapes = list(shapes)
    d.layer(0).cuts = [Cut(**cut)]
    return d


def test_matrix_and_flatten():
    m = g.mul(g.rotate_at(30, 5, 7), g.scale_at(2, 3, 1, 1))
    x, y = g.apply(m, 4, 9)
    assert g.apply(g.inv(m), x, y) == pytest.approx((4, 9))
    (c, closed), = g.flatten(g.ellipse_path(50, 50), tol=0.01)
    assert closed and np.abs(np.hypot(*c.T) - 50).max() < 0.03
    assert (c[0] == c[-1]).all()


def test_even_odd_area():
    sq = lambda s: np.array([[-s, -s], [s, -s], [s, s], [-s, s], [-s, -s]], float)
    assert g.rings_to_area([sq(10), sq(5), sq(2)]).area == pytest.approx(400 - 100 + 16)
    assert g.rings_to_area([sq(10), sq(10) + 10]).area == pytest.approx(400 + 400 - 2 * 100)


def test_inner_first_and_start():
    d = doc_with(Shape.rect(0, 0, 100, 100), Shape.rect(40, 40, 10, 10), Shape.rect(60, 60, 5, 5))
    q = build_plan(d).ops[0].polys
    areas = [np.ptp(r[:, 0]) for r in q]
    assert areas[-1] == pytest.approx(100) and all(g.is_closed(r) for r in q)


@pytest.mark.parametrize("right,front", [(False, False), (True, False), (False, True), (True, True)])
def test_vector_roundtrip_every_origin(right, front):
    dv = dev(origin_right=right, origin_front=front)
    d = doc_with(Shape.rect(10, 20, 300, 5, 1), Shape.ellipse(200, 300, 30, 20),
                 speed=25, max_power=60, min_power=20)
    plan = build_plan(d)
    job = parse_rd(encode(build_job(plan, dv)))
    assert job.checksum_ok and job.ref == "absolute" and len(job.layers) == 1
    la = job.layers[0]
    assert (la.speed, la.pmin, la.pmax, la.air) == (25, pytest.approx(20, abs=.01), pytest.approx(60, abs=.01), True)
    assert len(la.polys) == len(plan.ops[0].polys)
    for got, want in zip(la.polys, plan.ops[0].polys):
        back = np.array([dv.from_machine(*v) for v in got / 1000])
        want = want[np.concatenate([[True], np.hypot(*np.diff(np.round(want, 3), axis=0).T) > 0])]
        assert np.abs(back - want).max() < 0.0011
    if right and not front:       # zero w prawym tylnym rogu, X rośnie w lewo
        assert job.bbox[0] == 900000 - 310000 and job.bbox[1] == 20000


@pytest.mark.parametrize("angle,mode", [(0, 1), (90, 3)])
@pytest.mark.parametrize("bidir", [True, False])
def test_fill_area(angle, mode, bidir):
    d = doc_with(Shape.rect(100, 100, 40, 40), Shape.rect(110, 110, 10, 10),
                 mode="fill", interval=0.2, angle=angle, bidir=bidir)
    plan = build_plan(d)
    la = parse_rd(encode(build_job(plan, dev()))).layers[0]
    assert la.mode == mode + (0 if bidir else 1)
    total = sum(g.poly_len(q) for q in la.polys) / 1000 * 0.2
    assert total == pytest.approx(1600 - 100, rel=0.01)
    ax = 0 if angle == 0 else 1
    dirs = {np.sign(q[-1, ax] - q[0, ax]) for q in la.polys}
    assert len(dirs) == (2 if bidir else 1)


def test_fill_any_angle_and_crosshatch():
    d = doc_with(Shape.ellipse(200, 200, 20, 20), mode="fill", interval=0.1, angle=37, crosshatch=True)
    plan = build_plan(d)
    assert [o.kind for o in plan.ops] == ["vector", "vector"]
    for o in plan.ops:
        assert sum(map(g.poly_len, o.polys)) * 0.1 == pytest.approx(math.pi * 400, rel=0.01)


def test_offset_fill():
    o = build_plan(doc_with(Shape.rect(0, 0, 20, 20), mode="offset", interval=0.5)).ops[0]
    assert len(o.polys) == 20 and sum(map(g.poly_len, o.polys)) * 0.5 == pytest.approx(400, rel=0.02)


def test_kerf_tabs_leads_perf():
    w = lambda **k: build_plan(doc_with(Shape.rect(50, 50, 100, 100), Shape.rect(80, 80, 20, 20), **k)).ops[0].polys
    k = w(kerf=0.1)
    assert sorted(round(np.ptp(q[:, 0]), 3) for q in k) == [19.8, 100.2]       # otwór mniejszy, detal większy
    t = w(tabs=4, tab_size=1)
    assert sum(map(g.poly_len, t)) == pytest.approx(480 - 8, abs=0.01)
    pf = w(perf=True, perf_on=2, perf_off=3)
    assert sum(map(g.poly_len, pf)) == pytest.approx(480 * 0.4, rel=0.01)
    le = w(lead_in=3)
    outer = max(le, key=g.poly_len); inner = min(le, key=g.poly_len)
    assert not (50 < outer[0, 0] < 150 and 50 < outer[0, 1] < 150)             # najazd po stronie odpadu
    assert 80 < inner[0, 0] < 100 and 80 < inner[0, 1] < 100


@pytest.mark.parametrize("mode", ["threshold", "atkinson", "floyd", "jarvis", "stucki", "sierra",
                                  "ordered", "halftone", "newsprint", "random"])
def test_dither_keeps_brightness(mode):
    for level in (64, 128, 200):
        a = np.full((200, 220), level, np.uint8)
        cover = raster.dither(a, mode, 0.1).mean()
        if mode != "threshold":
            assert cover == pytest.approx(1 - level / 255, abs=0.07 if mode != "atkinson" else 0.2)


def test_floyd_matches_reference():
    """Wersja wektorowa musi dać dokładnie to samo co klasyczna pętla."""
    a = np.random.default_rng(3).integers(0, 256, (23, 31)).astype(np.uint8)
    for name, k in raster.KERNELS.items():
        b = np.pad(a.astype(np.float32), ((0, 2), (2, 2))); out = np.zeros(a.shape, bool)
        for r in range(23):
            for c in range(31):
                v = b[r, c + 2]; out[r, c] = v < 128
                e = v - (0 if v < 128 else 255)
                for dx, dy, w in k: b[r + dy, c + 2 + dx] += e * w
        assert (raster.diffuse(a, k) == out).mean() > 0.995, name


@pytest.mark.parametrize("cross", [False, True])
def test_image_rows(cross):
    a = np.full((100, 200), 255); a[20:40, 50:150] = 0
    s = Shape.image(png(a), 20, 10, 100, 100)
    d = doc_with(s, mode="image", dither="threshold", interval=0.1, crosshatch=cross)
    plan = build_plan(d)
    assert len(plan.ops) == (2 if cross else 1)
    for o in plan.ops:
        assert o.bbox() == pytest.approx((95, 97, 105, 99), abs=0.11)
    la = parse_rd(encode(build_job(plan, dev()))).layers[0]
    assert sum(map(g.poly_len, la.polys)) / 1000 * 0.1 == pytest.approx(20, rel=0.02)


def test_gray_power():
    a = np.tile(np.linspace(0, 255, 256), (10, 1))
    d = doc_with(Shape.image(png(a), 25.6, 1, 50, 50), mode="image", dither="gray", interval=0.1,
                 min_power=10, max_power=50)
    o = build_plan(d).ops[0]
    assert o.gray and o.rows[0].on.max() <= 50 and o.rows[0].on.min() >= 10
    cmds = build_job(build_plan(d), dev())
    assert sum(c[0] == 0xC7 for c in cmds) > 100


def test_relative_modes_and_bounds():
    d = doc_with(Shape.rect(-50, 10, 100, 20))
    plan = build_plan(d)
    with pytest.raises(JobError):
        build_job(plan, dev())
    job = parse_rd(encode(build_job(plan, dev(), JobOptions("current", (0, 20)))))
    assert job.ref == "current" and job.bbox == (-50000, -10000, 50000, 10000)
    f = parse_rd(encode(frame_job(plan.bbox(), dev(), JobOptions("origin", (0, 20)))))
    assert f.layers == [] and f.ref == "origin"          # ramka nigdy nie włącza lasera


def test_rotary_scales_one_axis():
    d = doc_with(Shape.rect(100, 100, 50, 50))
    dv = dev(rotary=True, rotary_mm_per_rev=100, rotary_diameter=100 / math.pi / 2)
    b = parse_rd(encode(build_job(build_plan(d), dv))).bbox
    assert (b[2] - b[0], b[3] - b[1]) == (50000, 100000)


def test_scan_offset_only_reverse_shift():
    d = doc_with(Shape.rect(100, 100, 10, 1), mode="fill", interval=0.5, speed=200)
    dv = dev(origin_right=False, scan_offsets=[[100, 0.1], [200, 0.2]])
    q = parse_rd(encode(build_job(build_plan(d), dv))).layers[0].polys
    assert [min(a[:, 0]) for a in q] == [100100, 99900]


def test_estimate_and_undo_and_save(tmp_path):
    d = doc_with(Shape.rect(0, 0, 100, 100), speed=100)
    e = estimate(build_plan(d), dev(), (0, 0))
    assert e["cut"] == pytest.approx(400) and 4 < e["time"] < 5
    d.checkpoint(); d.shapes.append(Shape.image(png(np.zeros((4, 4))), 5, 5)); d.layer(3)
    f = str(tmp_path / "a.lpr"); d.save(f)
    e2 = Document.load(f)
    assert [s.kind for s in e2.shapes] == ["rect", "image"] and e2.shapes[1].p["png"] == d.shapes[1].p["png"]
    assert d.undo() and len(d.shapes) == 1 and d.redo() and len(d.shapes) == 2


def test_chain_and_overlaps():
    L = [np.array(a, float) for a in ([[0, 0], [10, 0]], [[10, 10], [10, 0]], [[0, 10], [10, 10]], [[0, 0], [0, 10]])]
    r, = g.chain(L); assert g.is_closed(r)
    a = np.array([[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]], float)
    assert sum(map(g.poly_len, g.remove_overlaps([a, a + [10, 0]]))) == pytest.approx(70)


def test_trace():
    yy, xx = np.mgrid[0:200, 0:200]
    a = np.where(np.hypot(xx - 100, yy - 100) < 60, 0, 255); a[90:110, 90:110] = 255
    r = raster.trace({"png": png(a), "w": 20, "h": 20})
    assert len(r) == 2 and g.rings_to_area(r).area == pytest.approx(math.pi * 36 - 4, rel=0.02)


def test_long_gaps_in_scan_are_split_exactly():
    """Odcinki dłuższe niż zakres ruchu względnego dzielone są bez utraty mikrometrów."""
    from laserpilot.core.devices import Device
    from laserpilot.core.model import Cut, Document, Shape
    from laserpilot.core.planner import build_plan
    from laserpilot.ruida.rdfile import build_job, parse_rd
    from laserpilot.ruida.protocol import Swizzler
    doc = Document()
    doc.shapes = [Shape.rect(10, 10, 3, 1), Shape.rect(100.123, 10, 77.777, 1), Shape.rect(400, 10, 8.191, 1)]
    doc.layer(0).cuts = [Cut(mode="fill", interval=.5)]
    for right in (False, True):
        dev = Device(origin_right=right)
        cmds = build_job(build_plan(doc), dev)
        job = parse_rd(Swizzler(0x88).encode(b"".join(cmds)))
        assert job.checksum_ok
        spans = {tuple(sorted((int(q[0, 0]), int(q[-1, 0])))) for q in job.layers[0].polys}
        want = [(10000, 13000), (100123, 177900), (400000, 408191)]
        if right:
            want = [(900000 - b, 900000 - a) for a, b in want]
        assert spans == set(want)
