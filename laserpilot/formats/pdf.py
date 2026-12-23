"""Import PDF i AI (AI zapisane ze zgodnością PDF) przez PDFium."""
from __future__ import annotations

import ctypes

import pypdfium2 as pdfium
import pypdfium2.raw as c

from ..core import geometry as g
from ..core.model import Shape
from ..core.raster import to_png
from ..i18n import tr
from . import nearest_layer

PT = 25.4 / 72


def _page_matrix(page):
    """Współrzędne PDF (Y w górę, punkty) -> strona tak, jak ją widać [mm], z uwzględnieniem /Rotate."""
    x0, y0, x1, y1 = page.get_cropbox()
    r = page.get_rotation() % 360
    m = {0: (1, 0, 0, -1, -x0, y1), 90: (0, 1, 1, 0, -y0, -x0),
         180: (-1, 0, 0, 1, x1, -y0), 270: (0, -1, -1, 0, y1, x1)}[r]
    return tuple(v * PT for v in m)


def _matrix(o):
    f = c.FS_MATRIX()
    c.FPDFPageObj_GetMatrix(o, f)
    return f.a, f.b, f.c, f.d, f.e, f.f


def _objects(count, get, m, depth=0):
    """Obiekty strony razem z zagnieżdżonymi formularzami (XObject), z pełną macierzą."""
    for i in range(count):
        o = get(i)
        if not o:
            continue
        k = c.FPDFPageObj_GetType(o)
        full = g.mul(m, _matrix(o))
        if k == c.FPDF_PAGEOBJ_FORM:
            if depth < 12:
                yield from _objects(c.FPDFFormObj_CountObjects(o), lambda j, o=o: c.FPDFFormObj_GetObject(o, j),
                                    full, depth + 1)
        else:
            yield k, o, full


def _rgb(fn, o):
    v = [ctypes.c_uint() for _ in range(4)]
    return tuple(x.value for x in v[:3]) if fn(o, *v) else (0, 0, 0)


def _path(o):
    """Ścieżka w układzie obiektu: (domknięta, start, segmenty)."""
    subs, st, segs, ctrl = [], None, [], []

    def flush(closed):
        nonlocal st, segs
        if st is not None and segs:
            end = segs[-1][-2:]
            near = abs(end[0] - st[0]) + abs(end[1] - st[1]) < 1e-3
            if near and len(segs) > 1 and len(segs[-1]) == 2:
                segs.pop()
            subs.append((closed or near, st, tuple(segs)))
        segs = []

    x, y = ctypes.c_float(), ctypes.c_float()
    for i in range(c.FPDFPath_CountSegments(o)):
        s = c.FPDFPath_GetPathSegment(o, i)
        c.FPDFPathSegment_GetPoint(s, x, y)
        q, k = (x.value, y.value), c.FPDFPathSegment_GetType(s)
        if k == c.FPDF_SEGMENT_MOVETO:
            flush(False)
            st, ctrl = q, []
        elif k == c.FPDF_SEGMENT_LINETO:
            if st is None:
                st = q
            segs.append(q)
        else:
            ctrl += q
            if len(ctrl) == 6:
                segs.append(tuple(ctrl))
                ctrl = []
        if c.FPDFPathSegment_GetClose(s):
            first = st
            flush(True)
            st = first
    flush(False)
    return tuple(subs)


def _string(fn, *a, wide=False) -> str:
    n = fn(*a, None, 0)
    if n <= (2 if wide else 1):
        return ""
    b = ctypes.create_string_buffer(n)
    fn(*a, ctypes.cast(b, ctypes.POINTER(c.FPDF_WCHAR)) if wide else b, n)
    return b.raw[:n].decode("utf-16-le" if wide else "utf-8", "replace").rstrip("\0")


def load_pdf(path: str, page_no: int = 0) -> list[Shape]:
    try:
        doc = pdfium.PdfDocument(path)
        page = doc[page_no]
    except (pdfium.PdfiumError, IndexError, OSError) as e:
        raise ValueError(tr("to nie jest PDF ani AI zgodny z PDF ({e})", e=e)) from e
    text = page.get_textpage()
    out: list[Shape] = []
    images, texts = [], []
    try:
        for k, o, m in _objects(c.FPDFPage_CountObjects(page), lambda i: c.FPDFPage_GetObject(page, i),
                                _page_matrix(page)):
            if k == c.FPDF_PAGEOBJ_PATH:
                fill, stroke = ctypes.c_int(), ctypes.c_int()
                c.FPDFPath_GetDrawMode(o, fill, stroke)
                if not fill.value and not stroke.value:
                    continue
                subs = _path(o)
                if subs:
                    col = _rgb(c.FPDFPageObj_GetStrokeColor if stroke.value else c.FPDFPageObj_GetFillColor, o)
                    out.append(Shape.path_shape(g.transform_path(subs, m), nearest_layer(*col)))
            elif k == c.FPDF_PAGEOBJ_IMAGE:
                try:
                    im = pdfium.PdfImage(o, page=page, pdf=doc).get_bitmap(render=False).to_pil()
                except pdfium.PdfiumError:
                    continue                                    # nieobsługiwany format obrazu
                w, h = im.size
                s = Shape.image(to_png(im if im.mode in ("L", "RGB") else im.convert("RGB")), w, h)
                s.m = g.mul(m, (1 / w, 0, 0, -1 / h, 0.5, 0.5))
                images.append(s)
            elif k == c.FPDF_PAGEOBJ_TEXT:
                t = _string(c.FPDFTextObj_GetText, o, text, wide=True).replace("\r", "").replace("\n", " ")
                if not t.strip() or c.FPDFTextObj_GetTextRenderMode(o) == c.FPDF_TEXTRENDERMODE_INVISIBLE:
                    continue
                size = ctypes.c_float()
                c.FPDFTextObj_GetFontSize(o, size)
                font = c.FPDFTextObj_GetFont(o)
                name = _string(c.FPDFFont_GetBaseFontName, font).split("+")[-1]
                low = name.lower()
                # wysokość liter z macierzy: tekst bywa skalowany macierzą, a nie rozmiarem czcionki
                u, v = (m[0], m[1]), (m[2], m[3])
                hgt = size.value * g.math.hypot(*v) * 0.716
                if hgt < 0.05:
                    continue
                s = Shape("text", nearest_layer(*_rgb(c.FPDFPageObj_GetFillColor, o)), p={
                    "text": t, "size": hgt, "align": "left",
                    "font": name.split("-")[0].split(",")[0], "bold": "bold" in low or "black" in low,
                    "italic": "italic" in low or "oblique" in low})
                a = g.math.degrees(g.math.atan2(u[1], u[0]))
                s.m = g.mul(g.mul(g.translate(m[4], m[5]), g.rotate_at(a)), g.translate(0, -hgt / 2))
                texts.append(s)
    finally:
        text.close()
        page.close()
        doc.close()
    out += images + texts
    if not out:
        raise ValueError(tr("strona nie zawiera grafiki wektorowej, tekstu ani obrazów"))
    return out
