"""Import i eksport plików."""
from __future__ import annotations

import os

from ..i18n import tr
from ..core import geometry as g
from ..core.model import PALETTE, Cut, Document, Layer, Shape

IMPORT_FILTER = (tr("Wszystkie obsługiwane (*.svg *.dxf *.pdf *.ai *.lbrn *.lbrn2 *.rd *.png *.jpg "
                 "*.jpeg *.bmp *.gif *.tif *.tiff *.webp);;SVG (*.svg);;DXF (*.dxf);;"
                 "PDF / AI (*.pdf *.ai);;LightBurn (*.lbrn *.lbrn2);;Ruida RD (*.rd);;"
                 "Obrazy (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp)"))
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}


class ImportError_(Exception):
    """Pliku nie da się wczytać."""


def nearest_layer(r: int, gr: int, b: int) -> int:
    def d(i):
        c = PALETTE[i]
        return ((int(c[1:3], 16) - r) ** 2 + (int(c[3:5], 16) - gr) ** 2
                + (int(c[5:7], 16) - b) ** 2)
    return min(range(len(PALETTE)), key=d)


def import_file(path: str, device) -> tuple[list[Shape], dict[int, Layer]]:
    """Zwraca (kształty, ustawienia warstw z pliku - jeśli je zawiera)."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in IMAGE_EXT:
            from ..core.raster import load_image_file
            png, w, h = load_image_file(path)
            k = min(1.0, device.width * 0.9 / w, device.height * 0.9 / h)
            return [Shape.image(png, w * k, h * k, w * k / 2, h * k / 2)], {}
        if ext == ".svg":
            from .svg import load_svg
            return load_svg(path), {}
        if ext == ".dxf":
            from .dxf import load_dxf
            return load_dxf(path), {}
        if ext in (".pdf", ".ai"):
            from .pdf import load_pdf
            return load_pdf(path), {}
        if ext in (".lbrn", ".lbrn2"):
            from .lbrn import load_lbrn
            return load_lbrn(path, device)
        if ext == ".rd":
            return load_rd(path, device)
    except (OSError, ValueError, KeyError, SyntaxError, RuntimeError) as e:
        raise ImportError_(tr("Nie udało się wczytać {a}: {e}", a=os.path.basename(path), e=e)) from e
    raise ImportError_(tr("Nieobsługiwany format: {ext}", ext=ext))


def load_rd(path: str, dev):
    from ..core.devices import Device
    from ..ruida.rdfile import parse_rd
    import numpy as np
    with open(path, "rb") as f:
        job = parse_rd(f.read())
    if not job.layers:
        raise ValueError(tr("plik .rd jest pusty lub uszkodzony"))
    shapes, layers = [], {}
    d: Device = dev
    for la in job.layers:
        i = nearest_layer(*la.color)
        while i in layers:
            i = (i + 1) % len(PALETTE)
        polys = []
        for q in la.polys:
            m = q / 1000
            if job.ref == "absolute":
                m = np.array([d.from_machine(*v) for v in m])
            else:                              # zadanie względne: ustaw przy środku stołu
                m = np.array([d.dir_to_machine(*v) for v in m]) + [d.width / 2, d.height / 2]
            polys.append(m)
        path_ = tuple(s for q in polys for s in g.path_from_points(q, g.is_closed(q)))
        shapes.append(Shape.path_shape(path_, i))
        on = la.mask or 1
        layers[i] = Layer(i, [Cut(mode="line", speed=la.speed, max_power=la.pmax,
                                  min_power=la.pmin, max_power2=la.pmax2, min_power2=la.pmin2,
                                  max_power3=la.pmax3, min_power3=la.pmin3, max_power4=la.pmax4,
                                  min_power4=la.pmin4, laser1=bool(on & 1), laser2=bool(on & 2),
                                  laser3=bool(on & 4), laser4=bool(on & 8), air=la.air,
                                  z_offset=d.z_machine(la.z) if d.job_z else 0.0)])
    return shapes, layers


# ------------------------------------------------------------ eksport
def export_svg(doc: Document, path: str, shapes=None) -> None:
    import base64
    from ..core.model import layer_color
    shapes = doc.shapes if shapes is None else shapes
    b = doc.bbox(shapes)
    if not b:
        raise ImportError_(tr("Brak elementów do eksportu."))
    w, h = b[2] - b[0], b[3] - b[1]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.4f}mm" height="{h:.4f}mm" '
           f'viewBox="{b[0]:.4f} {b[1]:.4f} {w:.4f} {h:.4f}">']
    for s, m in (x for sh in shapes for x in sh.leaves()):
        if s.kind == "image":
            mt = " ".join(f"{v:.6f}" for v in m)
            out.append(f'<image x="{-s.p["w"] / 2}" y="{-s.p["h"] / 2}" width="{s.p["w"]}" '
                       f'height="{s.p["h"]}" preserveAspectRatio="none" transform="matrix({mt})" '
                       f'href="data:image/png;base64,{base64.b64encode(s.p["png"]).decode()}"/>')
            continue
        d = []
        for closed, st, segs in g.transform_path(s.path(), m):
            d.append(f"M{st[0]:.4f} {st[1]:.4f}")
            d.extend(("L" if len(q) == 2 else "C") + " ".join(f"{v:.4f}" for v in q) for q in segs)
            if closed:
                d.append("Z")
        c = layer_color(s.layer)
        fill = c if doc.layer(s.layer).cuts[0].mode != "line" else "none"
        out.append(f'<path d="{"".join(d)}" fill="{fill}" fill-rule="evenodd" stroke="{c}" '
                   f'stroke-width="0.1"/>')
    out.append("</svg>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))


def export_dxf(doc: Document, path: str, shapes=None) -> None:
    import ezdxf
    from ..core.model import color_rgb
    d = ezdxf.new("R2010", units=4)
    ms = d.modelspace()
    for s, m in (x for sh in (doc.shapes if shapes is None else shapes) for x in sh.leaves()):
        if s.kind == "image":
            continue
        name = doc.layer(s.layer).title
        if name not in d.layers:
            d.layers.add(name).rgb = color_rgb(s.layer)
        for q, closed in g.flatten(s.path(), m, 0.01):
            pts = [(float(x), float(-y)) for x, y in (q[:-1] if closed else q)]
            ms.add_lwpolyline(pts, close=closed, dxfattribs={"layer": name})
    d.saveas(path)
