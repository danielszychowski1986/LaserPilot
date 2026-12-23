"""Ręczne mostki i wybrany początek cięcia: zapis w projekcie, planowanie, narzędzie na ekranie."""
import json

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent

from laserpilot.core import geometry as g, ops
from laserpilot.core.model import Cut, Document, Shape
from laserpilot.core.planner import build_plan
from tests.test_ui import drag, win  # noqa: F401


def doc(*shapes, **cut):
    d = Document()
    d.shapes = list(shapes)
    d.layer(0).cuts = [Cut(**cut)]
    return d


def polys(d, start=(0, 0)):
    o, = build_plan(d, start=start).ops
    return o.polys


def burned(qs, x, y, tol=.01):
    return any(g.nearest_on(q, x, y)[0] < tol for q in qs)


def square(**p):
    """Kwadrat 40 mm, lewy górny róg w (100, 100)."""
    s = Shape.rect(100, 100, 40, 40)
    for k, v in p.items():
        s.set_marks(k, v)
    return s


def test_gap_is_exactly_where_the_tab_is():
    q = polys(doc(square(tabs=[(5, -20), (20, 10)]), tab_size=2))
    assert len(q) == 3 and sum(map(g.poly_len, q)) == pytest.approx(160 - 4)
    for (x, y), dx, dy in (((125, 100), 1, 0), ((140, 130), 0, 1)):
        assert not burned(q, x, y, .9) and burned(q, x + 1.01 * dx, y + 1.01 * dy) and burned(q, x - 1.01 * dx, y - 1.01 * dy)


def test_manual_tabs_replace_automatic_only_on_their_shape():
    d = doc(square(tabs=[(0, -20)]), Shape.rect(200, 100, 40, 40), tabs=4, tab_size=1)
    q = polys(d)
    n = [sum(1 for p in q if lo <= p[:, 0].min() < lo + 50) for lo in (100, 200)]
    L = [sum(g.poly_len(p) for p in q if lo <= p[:, 0].min() < lo + 50) for lo in (100, 200)]
    assert n == [2, 5] and L == pytest.approx([159, 156])


def test_tab_across_the_start():
    s = square(tabs=[(-20, -20)], start=[(-20, -20)])
    q, = polys(doc(s, tab_size=4))
    assert g.poly_len(q) == pytest.approx(156) and not burned([q], 100, 100, 1.9)


@pytest.mark.parametrize("kw", [dict(overcut=6), dict(lead_in=3, lead_out=2), dict(lead_in=3, overcut=6, lead_out=1)])
def test_tab_survives_overcut_and_leads(kw):
    """Zakładka na końcu nie może przeciąć mostka, a wejście nie może go przesunąć."""
    s = square(tabs=[(3, -20)], start=[(0, -20)])
    q = polys(doc(s, tab_size=2, **kw))
    assert not burned(q, 123, 100, .95) and burned(q, 124.1, 100) and burned(q, 121.9, 100)
    assert burned(q, 100, 120) and burned(q, 140, 120)


@pytest.mark.parametrize("kerf", [.3, -.3])
def test_tab_and_start_follow_kerf(kerf):
    q = polys(doc(square(tabs=[(0, -20)], start=[(20, 5)]), tab_size=2, kerf=kerf))
    assert q[0][0] == pytest.approx((140 + kerf, 125)) and q[-1][-1] == pytest.approx((140 + kerf, 125))
    assert not burned(q, 120, 100 - kerf, .9) and burned(q, 122, 100 - kerf)


def test_chosen_start_wins_over_the_nearest_corner():
    a, b = square(start=[(20, 0)]), Shape.rect(200, 100, 40, 40)
    q = polys(doc(a, b))
    assert q[0][0] == pytest.approx((140, 120)) and g.is_closed(q[0]) and g.poly_len(q[0]) == pytest.approx(160)
    assert q[1][0] == pytest.approx((200, 100))                   # drugi nadal od najbliższego rogu
    q, = polys(doc(square(start=[(20, 0)]), lead_in=2))
    assert q[1] == pytest.approx((140, 120))                      # wejście też zaczyna tam, gdzie wskazano


def test_open_line_starts_from_chosen_end():
    s = Shape.path_shape(g.path_from_points([(0, 0), (50, 0), (50, 50)]))
    assert polys(doc(s))[0][0] == pytest.approx((0, 0))
    s.set_marks("start", [(50, 40)])
    s.set_marks("tabs", [(25, 0)])
    q = polys(doc(s, tab_size=2))
    assert q[0][0] == pytest.approx((50, 50)) and len(q) == 2 and not burned(q, 25, 0, .9)


def test_marks_follow_the_shape_and_are_saved():
    s = square(tabs=[(0, -20)], start=[(20, 0)])
    s.transform(g.mul(g.rotate_at(90, 120, 120), g.scale_at(2, 1, 120, 120)))
    d = doc(Shape.group([s.clone(), Shape.rect(300, 300, 5, 5)]), tab_size=2)
    d = Document.from_dict(json.loads(json.dumps(d.to_dict())))
    s = d.shapes[0].children[0]
    assert s.p["tabs"] == ((0.0, -20.0),) and s.p["start"] == ((20.0, 0.0),)
    q = polys(d)
    assert not burned(q, 140, 120, .9) and burned(q, 140, 121.1) and burned(q, 100, 120)
    assert any(p[0] == pytest.approx((120, 160)) for p in q)


def test_marks_survive_editing():
    s = square(tabs=[(0, -20), (20, 0)], start=[(0, 20)])
    p, = ops.to_paths(s)
    assert np.allclose(p.p["tabs"], ((120, 100), (140, 120))) and p.p["start"][0] == pytest.approx((120, 140))
    two = Shape.path_shape(g.rect_path(10, 10) + g.transform_path(g.rect_path(4, 4), g.translate(20, 0)))
    two.set_marks("tabs", [(0, 5), (20, 2)])
    a, b = ops.break_apart(two)
    assert a.p["tabs"] == ((0, 5),) and b.p["tabs"] == ((20, 2),)
    f, = ops.fillet(s, 3)
    assert len(f.p["tabs"]) == 2 and not burned(polys(doc(f, tab_size=2)), 120, 100, .9)
    s.set_param(w=60)                                              # mostek zostaje na obrysie także po zmianie wymiaru
    q = polys(doc(s, tab_size=2))
    assert len(q) == 3 and not burned(q, 150, 120, .9)


def test_too_short_contour_is_reported():
    s = Shape.rect(0, 0, 2, 2)
    s.set_marks("tabs", [(0, -1), (0, 1)])
    p = build_plan(doc(s, tab_size=5))
    assert "za krótki" in p.warnings[0] and len(p.ops[0].polys) == 1


# ------------------------------------------------------------ narzędzie
def click(c, *at, double=False):
    p = c.T().map(QPointF(*at))
    L, N = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    M = Qt.KeyboardModifier.NoModifier
    for t, bts, fn in ((QEvent.Type.MouseButtonPress, L, c.mousePressEvent), (QEvent.Type.MouseButtonRelease, N, c.mouseReleaseEvent)):
        fn(QMouseEvent(t, p, c.mapToGlobal(p), L, bts, M))
    if double:
        c.mouseDoubleClickEvent(QMouseEvent(QEvent.Type.MouseButtonDblClick, p, c.mapToGlobal(p), L, L, M))
        c.mouseReleaseEvent(QMouseEvent(QEvent.Type.MouseButtonRelease, p, c.mapToGlobal(p), L, N, M))


def test_tool_adds_moves_and_removes(win, qapp):
    c = win.canvas
    win.add_shapes([square()])
    c.set_selection([])
    c.set_tool("tabs")
    s, = c.doc.shapes
    click(c, 125, 100)
    assert s.p["tabs"] == (pytest.approx((5, -20), abs=.01),) and c.sel == [s]
    drag(c, (125, 100), (142, 130))                                # przez narożnik na sąsiedni bok
    assert s.p["tabs"] == (pytest.approx((20, 10), abs=.01),)
    qapp.processEvents()
    c.grab()
    click(c, 140, 130)
    assert "tabs" not in c.doc.shapes[0].p
    win.acts["undo"].trigger()
    s, = c.doc.shapes
    assert len(s.p["tabs"]) == 1
    c.set_selection([s])
    drag(c, (100, 100), (118, 141))                                # początek cięcia
    assert s.p["start"] == (pytest.approx((-2, 20), abs=.01),)
    click(c, 118, 140, double=True)
    assert "start" not in c.doc.shapes[0].p
    click(c, 300, 300)
    assert not c.sel


def test_spread_and_clear(win, qapp):
    c = win.canvas
    win.add_shapes([Shape.group([square(), Shape.ellipse(120, 120, 8, 8)])])
    c.set_tool("tabs")
    win._tabs_n = 3
    win.spread_tabs()
    a, b = c.doc.shapes[0].children
    assert len(a.p["tabs"]) == len(b.p["tabs"]) == 3
    c.set_tool("node")                                              # zmiana na ścieżkę nie gubi mostków
    win.to_path()
    assert [len(s.p["tabs"]) for s, _ in c.doc.shapes[0].leaves()] == [3, 3]
    c.set_tool("tabs")
    c.clear_marks("tabs")
    assert not any("tabs" in s.p for s, _ in c.doc.shapes[0].leaves())
