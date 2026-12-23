import math

import numpy as np
import pytest

from laserpilot.core import geometry as g
from laserpilot.core import ops
from laserpilot.core.model import Document, Shape
from laserpilot.core.planner import build_plan


def area(s):
    return g.rings_to_area(ops.rings_of(s)).area


def test_boolean_and_offset():
    a, b = Shape.rect(0, 0, 10, 10), Shape.rect(5, 0, 10, 10)
    assert area(ops.boolean([a, b], "union")) == pytest.approx(150)
    assert area(ops.boolean([a, b], "subtract")) == pytest.approx(50)
    assert area(ops.boolean([a, b], "intersect")) == pytest.approx(50)
    assert area(ops.boolean([a, b], "xor")) == pytest.approx(100)
    assert ops.boolean([a, Shape.rect(50, 50, 1, 1)], "intersect") is None
    o, = ops.offset([a], 2, corners="mitre")
    assert area(o) == pytest.approx(14 * 14)
    o, = ops.offset([a], 2, inward=True)
    assert area(o) == pytest.approx(36, abs=.01)
    assert ops.offset([a], 6, inward=True) == []


def test_fillet_keeps_size_and_rounds():
    s, = ops.fillet(Shape.rect(0, 0, 20, 10), 2)
    assert s.bbox() == pytest.approx((0, 0, 20, 10), abs=.01)
    assert area(s) == pytest.approx(200 - (4 - math.pi) * 4, abs=.1)     # tolerancja spłaszczania łuku
    s, = ops.fillet(Shape.path_shape(g.path_from_points([(0, 0), (10, 0), (10, 10)])), 3)
    assert not s.p["path"][0][0] and s.p["path"][0][1] == (0, 0)
    assert s.p["path"][0][2][-1][-2:] == (10, 10)


def test_join_break_close_duplicates():
    ln = lambda a, b: Shape.path_shape(g.path_from_points([a, b]))
    r = ops.join([ln((0, 0), (10, 0)), ln((10, 10), (10, 0)), ln((10, 10), (0, 0))])
    assert len(r) == 1 and r[0].p["path"][0][0]
    assert len(ops.break_apart(Shape.group([Shape.rect(0, 0, 1, 1), Shape.rect(3, 0, 1, 1)]))) == 2
    o = Shape.path_shape(g.path_from_points([(0, 0), (5, 0), (5, 5), (0, .2)]))
    assert ops.open_shapes([o]) == [o]
    assert ops.open_shapes([ops.close_paths(o, .5)]) == []
    a = Shape.rect(0, 0, 5, 5)
    assert ops.duplicates([a, a.clone(), Shape.rect(1, 0, 5, 5)]) != []
    assert len(ops.duplicates([a, a.clone(), Shape.rect(1, 0, 5, 5)])) == 1


def test_align_distribute_pack_arrays():
    s = [Shape.rect(0, 0, 10, 10), Shape.rect(30, 5, 4, 4), Shape.rect(90, 50, 10, 10)]
    ops.distribute(s, False, True)
    b = [q.bbox() for q in s]
    assert b[1][0] - b[0][2] == pytest.approx(b[2][0] - b[1][2])
    ops.align(s, "top")
    assert all(q.bbox()[1] == pytest.approx(50) for q in s)
    assert ops.pack(s, 40, 40, 2) == 0
    assert ops.pack([Shape.rect(0, 0, 100, 1)], 40, 40, 2) == 1
    n = ops.grid_array([Shape.rect(0, 0, 10, 5)], 3, 2, 1, 2)
    assert len(n) == 5 and n[-1].bbox() == pytest.approx((22, 7, 32, 12))
    c = ops.circular_array([Shape.rect(-1, 9, 2, 2)], 4, 0, 0)
    assert len(c) == 3 and c[1].bbox() == pytest.approx((-1, -11, 1, -9))
    k = ops.copy_along([Shape.rect(0, 0, 1, 1)], Shape.path_shape(g.path_from_points([(0, 0), (100, 0)])), 5)
    assert [round((q.bbox()[0] + q.bbox()[2]) / 2) for q in k] == [0, 25, 50, 75, 100]


def test_serial_numbers_in_array(qapp):
    t = Shape("text", 0, g.IDENT, {"text": "{serial:3}", "font": "Arial", "size": 5})
    doc = Document()
    doc.shapes = [t]
    ops.refresh_text(doc)
    new = ops.grid_array([t], 3, 1, 5, 0, doc.variables)
    assert [t.p["shown"]] + [q.p["shown"] for q in new] == ["001", "002", "003"]
    doc.shapes += new
    doc.variables["serial"] = 10
    assert ops.refresh_text(doc)
    assert [q.p["shown"] for q in doc.shapes] == ["010", "011", "012"]


def test_generators(qapp):
    doc = ops.material_test([100, 200], [10, 20, 40], size=5)
    plan = build_plan(doc)
    got = sorted((o.cut.speed, round(o.cut.max_power * o.power_scale, 3)) for o in plan.ops
                 if o.kind == "hscan")
    assert got == [(100, 10), (100, 20), (100, 40), (200, 10), (200, 20), (200, 40)]
    doc = ops.interval_test([.1, .2], 200, 20)
    assert sorted(len(o.rows) for o in build_plan(doc).ops if o.kind == "hscan") == [50, 100]


def test_qr_is_readable():
    import cv2
    s = ops.qr_code("https://example.com/abc", 40)
    assert s.bbox() == pytest.approx((-20, -20, 20, 20), abs=.01)
    im = ops.to_bitmap([s], 254)
    a = cv2.imdecode(np.frombuffer(im.p["png"], np.uint8), 0)
    a = cv2.copyMakeBorder(a, 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=255)
    assert cv2.QRCodeDetector().detectAndDecode(a)[0] == "https://example.com/abc"


def test_mask_and_similarity():
    from PIL import Image
    from laserpilot.core.raster import open_gray, to_png
    im = Shape.image(to_png(Image.new("L", (100, 100), 0)), 10, 10, 5, 5)
    a = np.asarray(open_gray(ops.mask_image(im, Shape.rect(0, 0, 5, 10)).p["png"]))
    assert a[50, 10] == 0 and a[50, 90] == 255
    m = ops.similarity((0, 0), (10, 0), (5, 5), (5, 25))
    assert g.apply(m, 0, 0) == pytest.approx((5, 5)) and g.apply(m, 10, 0) == pytest.approx((5, 25))
    m = ops.similarity((0, 0), (10, 0), (0, 0), (20, 0), False)
    assert g.apply(m, 10, 0) == pytest.approx((15, 0))
