"""Znaczniki druku: wykrywanie, kalibracja kamery, dopasowanie, pomiar na symulowanej kamerze."""
import math

import cv2
import numpy as np
import pytest

from laserpilot.core import geometry as g
from laserpilot.core import vision as v
from laserpilot.core.model import Shape
from laserpilot.core.simcam import SimCamera, true_cam


def draw(kind, x, y, d, W=1280, H=720, angle=0.0, noise=4, blur=1.2, shade=True, tilt=1.0, dark=True, seed=0):
    """Znacznik narysowany z nadpróbkowaniem; tilt < 1 spłaszcza go jak kamera pod kątem."""
    k = 4
    a = np.full((H * k, W * k), 235, np.uint8)
    r = d / 2
    t = math.radians(angle)
    R = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    F = lambda p: np.round(((np.asarray(p, float) @ R.T) * [1, tilt] + [x + 0.5, y + 0.5]) * k - 0.5).astype(np.int32)
    c = [(r * math.cos(u), r * math.sin(u)) for u in np.linspace(0, 2 * math.pi, 180)]
    if kind == "disc":
        cv2.fillPoly(a, [F(c)], 25)
    elif kind == "ring":
        cv2.polylines(a, [F(np.array(c) * 0.9)], True, 25, max(1, round(d * 0.1 * k)))
    elif kind == "square":
        cv2.fillPoly(a, [F([(-r, -r), (r, -r), (r, r), (-r, r)])], 25)
    else:
        w = d * 0.08
        for p in ([(-r, -w), (r, -w), (r, w), (-r, w)], [(-w, -r), (w, -r), (w, r), (-w, r)]):
            cv2.fillPoly(a, [F(p)], 25)
    a = cv2.resize(a, (W, H), interpolation=cv2.INTER_AREA).astype(np.float32)
    a = cv2.GaussianBlur(a, (0, 0), blur) if blur else a
    if shade:
        a *= np.linspace(0.45, 1.0, W, dtype=np.float32)[None]
    a = np.clip(a + np.random.default_rng(seed).normal(0, noise, a.shape), 0, 255).astype(np.uint8)
    return cv2.cvtColor(a if dark else 255 - a, cv2.COLOR_GRAY2BGR)


@pytest.mark.parametrize("kind", v.KINDS)
@pytest.mark.parametrize("size", [32, 120, 260])
@pytest.mark.parametrize("known", [True, False])
def test_detect_accuracy(kind, size, known):
    for i, (x, y, ang) in enumerate([(640.3, 360.7, 0), (300.45, 420.2, 12), (900.8, 250.15, 33)]):
        f = draw(kind, x, y, size, angle=ang, seed=i)
        m = v.detect(f, kind, size if known else None)
        assert m, (kind, size, ang)
        assert math.hypot(m[0].x - x, m[0].y - y) < 0.35, (kind, size, ang, m[0])
        assert m[0].size == pytest.approx(size, rel=0.12)


def test_detect_rejects_other_shapes():
    for draw_kind in v.KINDS:
        f = draw(draw_kind, 640, 360, 120)
        for k in v.KINDS:
            assert bool(v.detect(f, k, 120)) == (k == draw_kind), (draw_kind, k)
    f = draw("disc", 640, 360, 120)
    assert not v.detect(f, "disc", 60) and not v.detect(f, "disc", 240)         # inny rozmiar
    assert not v.detect(draw("disc", 20, 360, 120), "disc", 120)                # ucięte krawędzią
    assert not v.detect(np.full((480, 640, 3), 200, np.uint8), "disc", 50)
    assert not v.detect(np.random.default_rng(1).integers(0, 255, (480, 640, 3), np.uint8), "disc", 50)


def test_detect_among_text_and_light_marks():
    f = draw("disc", 500, 300, 110, noise=0, shade=False)
    cv2.putText(f, "o O 0 Napis 8 B", (560, 330), cv2.FONT_HERSHEY_SIMPLEX, 3, (20, 20, 20), 9, cv2.LINE_AA)
    cv2.circle(f, (200, 560), 30, (30, 30, 30), -1, cv2.LINE_AA)
    m = v.detect(f, "disc", 110)
    assert len(m) == 1 and math.hypot(m[0].x - 500, m[0].y - 300) < 0.3
    m = v.detect(draw("disc", 500, 300, 110, dark=False), "disc", 110, dark=False)
    assert m and math.hypot(m[0].x - 500, m[0].y - 300) < 0.3
    m = v.detect(draw("disc", 500, 300, 110, tilt=0.85), "disc", 100)            # kamera pod kątem
    assert m and math.hypot(m[0].x - 500, m[0].y - 300) < 0.4


def test_glare_does_not_move_centre():
    f = draw("disc", 640, 360, 160, noise=2)
    cv2.circle(f, (672, 340), 12, (240, 240, 240), -1, cv2.LINE_AA)               # odblask na farbie
    m = v.detect(f, "disc", 160)
    assert m and math.hypot(m[0].x - 640, m[0].y - 360) < 0.4


def test_fits():
    P = np.array([(0, 0), (200, 0), (200, 120), (0, 100)], float)
    t = math.radians(1.7)
    A = 1.004 * np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    Q = P @ A.T + [31, -12]
    for k, n in (("similar", 2), ("affine", 3), ("persp", 4), ("auto", 4)):
        f = v.fit_marks(P[:n], Q[:n], k)
        assert np.allclose(f.map([(50, 60)]), np.array([(50, 60)]) @ A.T + [31, -12], atol=1e-6)
        assert f.max_error < 1e-4
    f = v.fit_marks(P[:2], Q[:2], "rigid")
    assert f.scales == pytest.approx((1, 1)) and f.angle == pytest.approx(1.7)
    f = v.fit_marks(P[:1], Q[:1])
    assert f.kind == "shift" and np.allclose(f.map([(10, 0)]), [(41, -12)])
    f.shift = (0.3, -0.2)
    assert np.allclose(f.map([(10, 0)]), [(41.3, -12.2)])
    f = v.fit_marks(P, P * [1.01, 0.99] + 5)                                      # inny skurcz w X i Y
    assert f.scales == pytest.approx((1.01, 0.99)) and f.max_error < 1e-9
    f = v.fit_marks(P, Q + [(0, 0), (0, 0), (0.8, 0), (0, 0)])
    assert 0.1 < f.max_error < 0.8
    for bad in ((P, P[[1, 0, 2, 3]]), (P, P * 1.2), ([(0, 0), (50, 0), (100, 0.1)], [(0, 0), (50, 0), (100, 0)]),
                (P, P * [-1, 1])):
        with pytest.raises(v.VisionError):
            v.fit_marks(*bad)
    with pytest.raises(v.VisionError):
        v.fit_marks(P[:2], Q[:2], "affine")


def test_design_marks():
    sh = [Shape.ellipse(10, 10, 3, 3), Shape.ellipse(100, 10, 3, 3), Shape.ellipse(50, 50, 3, 9),
          Shape.ellipse(60, 80, 10, 10), Shape.rect(30, 30, 6, 6), Shape.ellipse(10, 10, 2.95, 2.95),
          Shape.path_shape(g.path_from_points([(77, 80), (83, 80)]) + g.path_from_points([(80, 77), (80, 83)]))]
    grp = Shape.group([Shape.ellipse(0, 0, 3, 3)])
    grp.transform(g.translate(100, 90))
    sh.append(grp)
    got = [(round(x), round(y)) for x, y, _ in v.design_marks(sh, "disc", 6)]
    assert got == [(10, 10), (100, 10), (100, 90)]
    assert [(round(x), round(y)) for x, y, _ in v.design_marks(sh, "square", 6)] == [(33, 33)]
    assert [(round(x), round(y)) for x, y, _ in v.design_marks(sh, "cross", 6)] == [(80, 80)]
    assert v.order_marks([(0, 0), (100, 0), (100, 50), (0, 50)], 0) == [0, 3, 2, 1]
    for k in v.KINDS:
        ms = v.make_marks((0, 0, 200, 100), k)
        found = v.design_marks(ms, k, 6)
        assert len(found) == 4
        P = [(x, y) for x, y, _ in found]                                         # arkusz położony odwrotnie
        assert v.fit_marks(P, [P[2], P[3], P[0], P[1]], "affine", 0.5).max_error > 1


class Rig:
    def __init__(self, sim, at):
        self.sim, self.at, self.moves = sim, at, 0

    def goto(self, x, y):
        self.at, self.moves = (round(x, 3), round(y, 3)), self.moves + 1

    def pos(self):
        return self.at

    def grab(self, quick=False):
        return self.sim.grab(self.at)

    def note(self, t):
        pass


def sheet(kind="disc", size=6.0):
    marks = v.make_marks((300, 200, 460, 300), kind, size)
    art = [Shape.rect(300, 200, 160, 100)]
    t = math.radians(1.6)
    A = 1.003 * np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    tf = lambda q: (np.asarray(q, float) - [380, 250]) @ A.T + [391.3, 243.6]
    return marks, art, tf


@pytest.mark.parametrize("kind", v.KINDS)
@pytest.mark.parametrize("mm,angle", [(0.05, 2.3), (0.05, 180 - 4), (0.03, 91)])
def test_calibrate_and_measure(kind, mm, angle):
    marks, art, tf = sheet(kind)
    true = true_cam(mm=mm, angle=angle)
    sim = SimCamera(true)
    sim.lay_sheet(marks + art, marks, tf, ring=kind == "ring")
    P = [(x, y) for x, y, _ in v.design_marks(marks, kind)]
    truth = tf(P)
    # operator ustawia kamerę z grubsza nad pierwszym znacznikiem
    rig = Rig(sim, (truth[0][0] - true.dx + 3, truth[0][1] - true.dy - 2))
    cam, rms = v.Seeker(rig, v.HeadCam(dx=true.dx, dy=true.dy), kind).calibrate()
    assert rms < 0.12
    assert cam.scale(1280) == pytest.approx(mm, rel=0.03)
    sk = v.Seeker(rig, cam, kind)
    o = v.order_marks(P)
    D = [P[i] for i in o]
    first = cam.locate(rig.at, 639.5, 359.5, 1280, 720)
    found = sk.run(D, first)
    err = np.hypot(*(np.array(found) - truth[o]).T)
    assert err.max() < 0.05, err
    f = v.fit_marks(D, found)
    pts = np.array([(300, 200), (460, 200), (460, 300), (300, 300)])
    assert np.hypot(*(f.map(pts) - tf(pts)).T).max() < 0.06


def test_measure_failures():
    marks, art, tf = sheet()
    sim = SimCamera()
    sim.lay_sheet(marks + art, marks, tf)
    c = true_cam()
    rig = Rig(sim, (100, 100))
    sk = v.Seeker(rig, c, reach=40)
    with pytest.raises(v.VisionError, match="Nie znalazłem"):
        sk.measure(700, 450)
    assert rig.moves < 40
    with pytest.raises(v.VisionError, match="Nie widzę"):
        v.Seeker(Rig(sim, (700, 450)), v.HeadCam()).calibrate()
    with pytest.raises(v.VisionError, match="nie sięga"):
        sk.measure(895 + 60, 300)
    # 25 mm od spodziewanego miejsca, poza polem widzenia: znajdzie ją spirala
    t = tf([(289, 311)])[0]
    assert sk.measure(t[0] + 25, t[1] + 25) == pytest.approx(tuple(t), abs=0.06)


def test_mosaic():
    marks, art, tf = sheet()
    c = true_cam()
    sim = SimCamera(c)
    sim.lay_sheet(marks + art, marks, tf)
    area = (270, 170, 500, 330)
    mo = v.Mosaic(area, c)
    P = v.scan_grid(area, c, (900, 600))
    for h in P:
        mo.add(sim.grab(h), h)
    a = mo.image()
    assert mo.wgt.min() > 0.001
    d = v.detect(a, "disc", 6 * mo.k)
    got = sorted((round(m.x / mo.k + 270, 1), round(m.y / mo.k + 170, 1)) for m in d)
    want = sorted(tuple(p) for p in tf([(x, y) for x, y, _ in v.design_marks(marks)]))
    assert len(got) == 4
    assert np.allclose(got, want, atol=0.6)
