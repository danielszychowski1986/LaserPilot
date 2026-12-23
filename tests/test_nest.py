"""Układanie części według obrysu."""
import math
import random

import pytest
from shapely.geometry import Polygon, box

from laserpilot.core import geometry as g, nest
from laserpilot.core.model import Shape
from tests.test_ui import wait, win  # noqa: F401

BED = (0, 0, 300, 200)


def poly(*p, closed=True):
    return Shape.path_shape(g.path_from_points(p, closed))


def outlines(r):
    return [p.outline() for p in r.placed]


def check(r, gap, area):
    ps = outlines(r)
    assert all(area.buffer(1e-3).covers(q) for q in ps)
    assert min((a.distance(b) for i, a in enumerate(ps) for b in ps[:i]), default=gap) >= gap - 1e-3
    for q, o in zip(r.placed, ps):                       # macierz dla kształtów daje to samo co obrys
        a = q.part.shapes[0].clone()
        a.transform(q.matrix())
        assert o.buffer(.05).covers(Polygon(g.flatten(a.path(), a.m, .05)[0][0]))


@pytest.mark.parametrize("right,front", [(False, False), (True, False), (False, True), (True, True)])
def test_gap_margin_and_corner(right, front):
    rnd = random.Random(5)
    s = [Shape.polygon(100 * i, 0, rnd.uniform(8, 25), rnd.randint(3, 7), rnd.choice([0, .5])) for i in range(18)]
    r = nest.Nester(nest.parts_of(s), BED, 1.5, 4, right=right, front=front).solve(0)
    assert len(r.placed) == 18 and not r.left
    check(r, 1.5, box(4, 4, 296, 196))
    b = [q.bounds for q in outlines(r)]
    if right:
        assert max(q[2] for q in b) == pytest.approx(296, abs=.1)
    else:
        assert min(q[0] for q in b) == pytest.approx(4, abs=.1)
    far = 200 - min(q[1] for q in b) if front else max(q[3] for q in b)
    assert far - 4 == pytest.approx(r.depth, abs=.01) and far < 130


def test_triangles_interlock_better_than_rectangles():
    s = [poly((0, 0), (60, 0), (0, 60)) for _ in range(8)]
    r = nest.Nester(nest.parts_of(s), BED, 1, 1).solve(0)
    assert r.depth < 70 and len(r.placed) == 8           # prostokątami zajęłyby dwa rzędy, czyli 122 mm
    one = nest.Nester(nest.parts_of(s), BED, 1, 1, (0,)).solve(0)
    assert one.depth > r.depth and {p.angle for p in one.placed} == {0}


def test_part_keeps_its_holes_and_text_together():
    s = [Shape.rect(0, 0, 50, 50), Shape.ellipse(25, 25, 5, 5), poly((5, 5), (20, 5), closed=False),
         Shape.rect(70, 0, 10, 10)]
    p = nest.parts_of(s)
    assert [len(q.shapes) for q in p] == [3, 1]
    # kontur z osobnych odcinków, jak w plikach DXF
    c = [(0, 0), (30, 0), (30, 30), (0, 30), (0, 0)]
    p, = nest.parts_of([poly(a, b, closed=False) for a, b in zip(c, c[1:])] + [Shape.ellipse(15, 15, 3, 3)])
    assert len(p.shapes) == 5 and p.outline.area == pytest.approx(900, abs=1)
    # kopie leżące na sobie są osobnymi częściami
    assert len(nest.parts_of([Shape.rect(0, 0, 9, 9) for _ in range(3)])) == 3


def test_what_does_not_fit_is_put_aside():
    s = [Shape.rect(0, 0, 140, 90) for _ in range(6)] + [Shape.rect(0, 200, 400, 5)]
    r = nest.Nester(nest.parts_of(s), BED, 2, 2).solve(0)
    assert len(r.placed) == 4 and len(r.left) == 3
    nest.set_aside(r.left, BED)
    assert all(q.shapes[0].bbox()[1] >= 205 for q in r.left)


def test_inside_a_shape_and_around_obstacles():
    skin = Polygon([(20, 20), (250, 10), (280, 150), (160, 190), (140, 120), (30, 180)])
    s = [Shape.polygon(400 + 40 * i, 0, 12, 5) for i in range(14)]
    r = nest.Nester(nest.parts_of(s), BED, 1, 3, inside=skin).solve(0)
    assert len(r.placed) == 14
    check(r, 1, skin.buffer(-3))
    hole = box(0, 0, 100, 100)
    r = nest.Nester(nest.parts_of(s), BED, 2, 2, obstacles=[hole]).solve(0)
    assert min(q.distance(hole) for q in outlines(r)) >= 2 - 1e-3


def test_more_time_never_gives_a_worse_result():
    rnd = random.Random(2)
    s = [Shape.rect(100 * i, 0, rnd.uniform(10, 80), rnd.uniform(10, 40)) for i in range(15)]
    n = nest.Nester(nest.parts_of(s), BED, 1, 1)
    assert n.solve(1).depth <= n.solve(0).depth + .5


def test_from_the_menu(win, qapp, monkeypatch):
    from laserpilot.ui import dialogs
    opt = {"how": "outline", "gap": 2, "margin": 5, "rotate": "90", "where": "table", "seconds": 0}
    monkeypatch.setattr(dialogs, "pack_dialog", lambda w: opt)
    c = win.canvas
    lock = Shape.rect(800, 0, 100, 100)                   # w rogu, w którym maszyna ma zero
    lock.locked = True
    win.add_shapes([lock, Shape.group([Shape.rect(300, 300, 60, 40), Shape.ellipse(330, 320, 5, 5)]),
                    Shape.polygon(400, 400, 30, 3), Shape.polygon(500, 400, 30, 3)])
    c.set_selection([])
    win.pack()
    assert c.doc.shapes[0].bbox() == pytest.approx((800, 0, 900, 100))
    b = [s.bbox() for s in c.doc.shapes[1:]]
    assert max(q[2] for q in b) == pytest.approx(798, abs=.6) and max(q[3] for q in b) < 75
    win.acts["undo"].trigger()
    assert c.doc.shapes[1].bbox()[0] == pytest.approx(300)
    opt.update(where="last")
    c.set_selection([c.doc.shapes[2], c.doc.shapes[1]])
    win.pack()                                            # trójkąt nie wejdzie do prostokąta 60 × 40 z marginesem
    assert any("Nie zmieściło" in m for m in win.msgs) and c.doc.shapes[2].bbox()[1] > 600


def test_dialog(win, qapp, monkeypatch):
    from laserpilot.ui import dialogs
    from laserpilot.ui.widgets import Form
    monkeypatch.setattr(Form, "exec", lambda self: (self.show(), qapp.processEvents(), self.f["gap"].setValue(3), self.hide(), 1)[-1])
    assert dialogs.pack_dialog(win)["gap"] == 3 and win.settings.ui["nest"]["gap"] == 3
    assert not math.isnan(dialogs.pack_dialog(win)["margin"])
