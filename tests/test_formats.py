import base64
import io

import numpy as np
import pytest
from PIL import Image

from laserpilot.core import geometry as g
from laserpilot.core.devices import Device
from laserpilot.core.model import Cut, Document, Shape
from laserpilot.core.planner import build_plan
from laserpilot.formats import ImportError_, export_dxf, export_svg, import_file
from laserpilot.ruida.rdfile import build_job, save_rd

DEV = Device(link="sim")


def bb(shapes):
    d = Document(); d.shapes = shapes
    return d.bbox()


def png():
    b = io.BytesIO(); Image.fromarray(np.zeros((10, 20), np.uint8)).save(b, "PNG"); return b.getvalue()


def test_svg(tmp_path, qapp):
    f = tmp_path / "a.svg"
    f.write_text(f'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
      width="100mm" height="50mm" viewBox="0 0 200 100">
      <g transform="translate(20 10)"><rect width="40" height="20" stroke="#ff0000" fill="none"/></g>
      <circle cx="100" cy="50" r="10" stroke="blue" fill="none"/>
      <path d="M0 0 L10 0 L10 10 Z M 20 20 q 5 5 10 0 a 5 5 0 0 1 10 0" stroke="black"/>
      <text x="10" y="90" font-size="20">Aą</text>
      <image x="150" y="0" width="40" height="20" xlink:href="data:image/png;base64,{base64.b64encode(png()).decode()}"/>
      </svg>''', encoding="utf8")
    s, _ = import_file(str(f), DEV)
    kinds = [x.kind for x in s]
    assert kinds.count("image") == 1 and kinds.count("text") == 1 and kinds.count("path") == 3
    rect = next(x for x in s if x.layer == 2)
    assert rect.bbox() == pytest.approx((10, 5, 30, 15), abs=1e-3)
    circ = next(x for x in s if x.layer == 1)
    assert circ.bbox() == pytest.approx((45, 20, 55, 30), abs=0.02)
    assert next(x for x in s if x.kind == "image").bbox() == pytest.approx((75, 0, 95, 10), abs=1e-3)
    t = next(x for x in s if x.kind == "text").bbox()
    assert t[0] == pytest.approx(5, abs=0.8) and 35 < t[1] < 45


def test_dxf_and_export(tmp_path, qapp):
    import ezdxf
    d = ezdxf.new(units=4); ms = d.modelspace()
    ms.add_line((0, 0), (100, 0), dxfattribs={"color": 1})
    ms.add_circle((50, 50), 20, dxfattribs={"color": 5})
    ms.add_lwpolyline([(0, 0, 0, 0, 1), (10, 0)], close=True)
    ms.add_arc((0, 0), 10, 0, 90); ms.add_ellipse((0, 0), (30, 0), 0.5)
    ms.add_spline([(0, 0), (10, 10), (20, 0)])
    b = d.blocks.new("B"); b.add_lwpolyline([(0, 0), (5, 0), (5, 5)], close=True)
    ms.add_blockref("B", (200, 0), dxfattribs={"xscale": 2, "yscale": 2, "rotation": 90})
    ms.add_text("Test", height=5)
    f = str(tmp_path / "a.dxf"); d.saveas(f)
    s, _ = import_file(f, DEV)
    assert len(s) == 8 and s[0].layer == 2 and s[1].layer == 1
    assert s[1].bbox() == pytest.approx((30, -70, 70, -30), abs=0.05)
    assert s[6].bbox() == pytest.approx((190, -10, 200, 0), abs=1e-6)
    doc = Document(); doc.shapes = s
    out = str(tmp_path / "b.dxf"); export_dxf(doc, out)
    assert bb(import_file(out, DEV)[0]) == pytest.approx(doc.bbox(), abs=0.05)
    out = str(tmp_path / "b.svg"); export_svg(doc, out)
    a, c = bb(import_file(out, DEV)[0]), doc.bbox()
    assert (a[2] - a[0], a[3] - a[1]) == pytest.approx((c[2] - c[0], c[3] - c[1]), abs=0.05)


def make_pdf(content: bytes, rotate=0, extra="", objs=(), box="0 0 595 842") -> bytes:
    """Najmniejszy poprawny PDF z podaną treścią strony; objs to dodatkowe obiekty od nr 6."""
    body = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [{box}] /Rotate {rotate} /Contents 4 0 R /Resources "
             f"<< /Font << /F1 5 0 R >> {extra} >> >>").encode(),
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>", *objs]
    out, at = b"%PDF-1.5\n", []
    for i, o in enumerate(body):
        at.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i + 1, o)
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(body) + 1) + b"".join(b"%010d 00000 n \n" % v for v in at)
    return out + b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(body) + 1, x)


def test_pdf(tmp_path, qapp):
    k = 25.4 / 72
    img = b"<< /Type /XObject /Subtype /Image /Width 2 /Height 1 /BitsPerComponent 8 /ColorSpace /DeviceGray " \
          b"/Length 2 >>\nstream\n\x00\xff\nendstream"
    form = b"q 1 0 0 RG 0 0 10 20 re S Q"
    frm = b"<< /Type /XObject /Subtype /Form /BBox [0 0 99 99] /Matrix [1 0 0 1 5 0] /Length %d >>\nstream\n%s\nendstream" % (
        len(form), form)
    page = (b"1 0 0 RG 72 626 72 144 re S  0 0 1 rg 300 500 m 350 500 l 350 550 l h f  0 0 0 RG "
            b"100 100 m 100 150 200 150 200 100 c S  100 300 m 180 300 l W n "
            b"q 72 0 0 36 400 406 cm /I0 Do Q  q 2 0 0 2 200 200 cm /X0 Do Q "
            b"BT /F1 12 Tf 72 442 Td (Napis) Tj ET")
    x = "/XObject << /I0 6 0 R /X0 7 0 R >>"
    f = tmp_path / "a.pdf"
    f.write_bytes(make_pdf(page, extra=x, objs=(img, frm)))
    s, _ = import_file(str(f), DEV)
    red = [q.bbox() for q in s if q.kind == "path" and q.layer == 2]
    assert red[0] == pytest.approx((72 * k, 72 * k, 144 * k, 216 * k), abs=0.01)
    assert red[1] == pytest.approx((210 * k, (842 - 240) * k, 230 * k, (842 - 200) * k), abs=0.01)   # formularz
    assert sum(q.kind == "path" for q in s) == 4                                  # bez ścieżki przycinającej
    assert all(q.p["path"][0][0] for q in s if q.kind == "path" and q.layer in (1, 2))
    im = next(q for q in s if q.kind == "image")
    assert im.bbox() == pytest.approx((400 * k, 400 * k, 472 * k, 436 * k), abs=0.02)
    assert g.apply(im.m, -1, -0.5) == pytest.approx((400 * k, 400 * k), abs=0.02)   # lewy górny róg
    t = next(q for q in s if q.kind == "text")
    assert t.p["text"] == "Napis" and t.p["bold"] and t.p["font"] == "Helvetica"
    assert t.bbox()[0] == pytest.approx(72 * k, abs=0.6) and t.bbox()[3] == pytest.approx(400 * k, abs=1.2)
    # obrócona strona: prostokąt 72 x 144 pt leży poziomo
    for r, want in ((90, (626, 72, 770, 144)), (180, (451, 626, 523, 770)), (270, (72, 451, 216, 523))):
        f.write_bytes(make_pdf(b"72 626 72 144 re S", r))
        b = import_file(str(f), DEV)[0][0].bbox()
        assert b == pytest.approx([v * k for v in want], abs=0.01), r
    f.write_bytes(make_pdf(b""))
    with pytest.raises(ImportError_):
        import_file(str(f), DEV)


@pytest.mark.parametrize("mx,my", [(False, False), (True, True)])
def test_lbrn(tmp_path, qapp, mx, my):
    f = tmp_path / "a.lbrn2"
    f.write_text(f'''<?xml version="1.0"?><LightBurnProject AppVersion="1.0.04" FormatVersion="1" MirrorX="{mx}" MirrorY="{my}">
    <CutSetting type="Cut"><index Value="0"/><name Value="Sklejka"/><maxPower Value="65"/><minPower Value="55"/><speed Value="12"/><numPasses Value="2"/><priority Value="1"/></CutSetting>
    <CutSetting type="Scan"><index Value="2"/><name Value="C02"/><maxPower Value="20"/><speed Value="300"/><interval Value="0.08"/><runBlower Value="0"/><priority Value="0"/></CutSetting>
    <Shape Type="Rect" CutIndex="0" W="40" H="20" Cr="0"><XForm>1 0 0 1 100 50</XForm></Shape>
    <Shape Type="Ellipse" CutIndex="2" Rx="5" Ry="8"><XForm>1 0 0 1 200 100</XForm></Shape>
    <Shape Type="Group"><XForm>1 0 0 1 0 0</XForm><Children>
      <Shape Type="Path" CutIndex="2"><XForm>1 0 0 1 10 10</XForm>
        <VertList>V0 0c0x1c1x1V10 0c0x10c0y5c1x1V10 10c0x1c1x10c1y5V0 10c0x1c1x1</VertList><PrimList>L0 1B1 2L2 3L3 0</PrimList></Shape></Children></Shape>
    </LightBurnProject>''', encoding="utf8")
    s, layers = import_file(str(f), DEV)
    assert [x.kind for x in s] == ["rect", "ellipse", "group"]
    c = layers[0].cuts[0]
    assert (layers[0].name, c.mode, c.speed, c.max_power, c.min_power, c.passes) == ("Sklejka", "line", 12, 65, 55, 2)
    c = layers[2].cuts[0]
    assert (c.mode, c.interval, c.air) == ("fill", 0.08, False)
    b = s[0].bbox()
    # w obu przypadkach współrzędne pliku są liczone od zera maszyny
    x, y = (900 - 100, 50) if mx else (100, 600 - 50)
    assert ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) == pytest.approx((x, y))
    p = s[2].children[0].p["path"]
    assert len(p) == 1 and p[0][0] and len(p[0][2]) == 3


def test_rd_import(tmp_path):
    d = Document(); d.shapes = [Shape.rect(100, 100, 50, 20), Shape.ellipse(300, 300, 20, 20, layer=2)]
    d.layer(2).cuts = [Cut(mode="fill", speed=250, max_power=22, min_power=11, interval=0.5)]
    for magic in (0x88, 0x11, 0x38):
        f = str(tmp_path / "a.rd"); save_rd(f, build_job(build_plan(d), DEV), magic)
        s, la = import_file(f, DEV)
        assert len(s) == 2 and la[2].cuts[0].speed == 250
        assert next(x for x in s if x.layer == 0).bbox() == pytest.approx((100, 100, 150, 120), abs=0.002)


def test_bad_files(tmp_path):
    for n in ("a.svg", "a.dxf", "a.pdf", "a.lbrn", "a.rd", "a.png", "a.xyz"):
        f = tmp_path / n; f.write_bytes(b"to nie jest poprawny plik")
        with pytest.raises(ImportError_):
            print(n, import_file(str(f), DEV))


def test_text(qapp):
    s = Shape("text", 0, p={"text": "HE", "size": 10, "font": "Arial"})
    b = s.bbox()
    assert b[3] - b[1] == pytest.approx(10, rel=0.02) and b[1] == pytest.approx(-5, abs=0.2)
    from laserpilot.core.text import expand_variables
    assert expand_variables("SN-{serial:4} {csv:2}", {"serial": 7, "csv": [["a", "b"]]}) == "SN-0007 b"
    s.set_param(bend=40); c = s.bbox(); assert c[3] - c[1] > 10.5
    s.set_param(bend=0, weld=True, text="B8"); assert len(s.path()) == 6
