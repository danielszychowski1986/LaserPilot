"""Uchwyt kamery na głowicę lasera CO2 (obejma na tubus soczewki) - model parametryczny.

    pip install cadquery
    python uchwyt.py                  pliki dla średnic z listy SREDNICE
    python uchwyt.py 26.5             obejma na tubus o podanej średnicy [mm]

Układ: oś Z = oś wiązki, +Y = od tubusu w stronę kamery. Wymiary w milimetrach.
"""
import sys
from pathlib import Path

import cadquery as cq

SREDNICE = [16, 20, 22, 24, 25, 28, 30, 35, 40]     # tubusy; w chińskich głowicach najczęściej 24 i 25
LUZ = 0.2           # dodatek do średnicy otworu obejmy
SZCZELINA = 1.0     # przerwa między połówkami obejmy, żeby śruby mogły ją zacisnąć
H = 16              # wysokość obejmy
M4 = 4.4            # otwór pod śrubę M4
NAKR = 7.3          # nakrętka M4 (7 mm) z luzem
GR = 5              # grubość wspornika i płyty
ROZ = 22            # rozstaw śrub wspornika
SZYBKA = 34         # średnica szybki ochronnej (plexi 2 mm)


def lico(d):
    """Odległość przedniej płaszczyzny obejmy od osi wiązki."""
    return d / 2 + 10


def os_kamery(d, wysuw):
    """Offset kamery od plamki dla wysuwu 0-14 mm."""
    return lico(d) + 41 + wysuw


def polowa(d):
    """Połówka obejmy po stronie +Y, z uszami; bez otworów."""
    x = max(d / 2 + 10.5, 22)
    b = (cq.Workplane("XY").circle(d / 2 + 6).extrude(H)
         .union(cq.Workplane("XY").box(2 * x + 10, 20, H, centered=(True, True, False)).edges("|Z").fillet(3)))
    return b, x


def tnij(b, d, x):
    b = b.cut(cq.Workplane("XY").circle((d + LUZ) / 2).extrude(H))
    b = b.intersect(cq.Workplane("XY").box(200, 200, H, centered=(True, False, False))
                    .translate((0, SZCZELINA / 2, 0)))
    for s in (-1, 1):
        b = b.cut(cq.Workplane("XZ").center(s * x, H / 2).circle(M4 / 2).extrude(-60))
    return b


def obejma_przod(d):
    b, x = polowa(d)
    b = b.union(cq.Workplane("XY").box(34, lico(d), H, centered=(True, False, False)))
    b = tnij(b, d, x)
    for s in (-1, 1):
        # nakrętka zacisku: gniazdo sześciokątne od strony kamery
        b = b.cut(cq.Workplane("XZ", origin=(s * x, 7, H / 2)).polygon(6, NAKR / 0.866).extrude(-10))
        # śruba wspornika i nakrętka wsuwana od góry
        b = b.cut(cq.Workplane("XZ", origin=(s * ROZ / 2, lico(d), H / 2)).circle(M4 / 2).extrude(10.5))
        b = b.cut(cq.Workplane("XY").box(NAKR, 3.6, H, centered=(True, True, False))
                  .translate((s * ROZ / 2, lico(d) - 5.3, H / 2 - 4.1)))
    return b


def obejma_tyl(d):
    b, x = polowa(d)
    return tnij(b, d, x).mirror("XZ")


def wspornik():
    """Y = 0 to płaszczyzna styku z obejmą, Z = 0 to spód półki."""
    w = cq.Workplane("XY").box(38, GR, 47, centered=(True, False, False)).edges("|Y and >Z").fillet(4)
    w = w.union(cq.Workplane("XY").box(38, 21, GR, centered=(True, False, False)).edges("|Z and >Y").fillet(3))
    for x in (-19, 16):
        w = w.union(cq.Workplane("YZ", origin=(x, 0, 0)).moveTo(GR, GR).lineTo(17, GR).lineTo(GR, 27).close()
                    .extrude(3))
    for s in (-1, 1):
        w = w.cut(cq.Workplane("XZ", origin=(s * ROZ / 2, 0, 28)).slot2D(28 + M4, M4, 90).extrude(-GR))
        w = w.cut(cq.Workplane("XY", origin=(s * ROZ / 2, 14, 0)).circle(M4 / 2).extrude(GR))
    return w


def plyta():
    """Środek okna kamery w (0, 0); język ze szczelinami w stronę obejmy (-Y)."""
    p = cq.Workplane("XY").box(84, 56, GR, centered=(True, True, False)).edges("|Z").fillet(6)
    p = p.union(cq.Workplane("XY").box(34, 30, GR, centered=(True, False, False)).translate((0, -47, 0)))
    p = p.cut(cq.Workplane("XY").box(13, 17, GR, centered=(True, False, False)).translate((0, -47, 0))
              .edges("|Z and >Y").fillet(6))
    p = p.edges("|Z and <Y").chamfer(2)
    p = p.cut(cq.Workplane("XY").circle(13.5).extrude(GR))
    for s in (-1, 1):
        p = p.cut(cq.Workplane("XY", origin=(s * ROZ / 2, -34, 0)).slot2D(14 + M4, M4, 90).extrude(GR))
        for t in (-1, 1):
            # opaski lub rzep wokół zwykłej kamery internetowej
            p = p.cut(cq.Workplane("XY", origin=(s * 28, t * 23.5, 0)).slot2D(14, 3.4).extrude(GR))
            # moduły USB 32 x 32 i 38 x 38 mm (otwory co 28 i 34 mm)
            for r in (14, 17):
                p = p.cut(cq.Workplane("XY", origin=(s * r, t * r, 0)).circle(1.15).extrude(GR))
    return p


def oslona():
    """Osłona obiektywu przed dymem i światłem z boku; Z = 0 to styk z płytą, szybka wchodzi od dołu."""
    o = cq.Workplane("XY").box(42, 42, 3, centered=(True, True, False)).edges("|Z").fillet(4)
    o = o.union(cq.Workplane("XY").circle(SZYBKA / 2 + 2).extrude(14))
    o = o.cut(cq.Workplane("XY").circle(SZYBKA / 2 - 2).extrude(14))
    o = o.cut(cq.Workplane("XY", origin=(0, 0, 11.8)).circle(SZYBKA / 2 + 0.2).extrude(2.2))
    for s in (-1, 1):
        for t in (-1, 1):
            o = o.cut(cq.Workplane("XY", origin=(s * 17, t * 17, 0)).circle(1.15).extrude(3))
            o = o.cut(cq.Workplane("XY", origin=(s * 17, t * 17, 3)).circle(2.6).extrude(14))
    return o.rotate((0, 0, 0), (1, 0, 0), 180)


def zlozenie(d=24, wysuw=0.0, dol=12.0):
    """Wszystkie części na swoich miejscach; dol = o ile półka jest niżej niż spód obejmy (6-34)."""
    y, z = lico(d), -dol
    return {
        "obejma-przod": obejma_przod(d),
        "obejma-tyl": obejma_tyl(d),
        "wspornik": wspornik().translate((0, y, z)),
        "plyta": plyta().translate((0, os_kamery(d, wysuw), z - GR)),
        "oslona": oslona().translate((0, os_kamery(d, wysuw), z - GR)),
    }


def do_druku(nazwa, b):
    """Położenie bez podpór."""
    if nazwa == "wspornik":
        b = b.rotate((0, 0, 0), (1, 0, 0), 90)
    elif nazwa == "oslona":
        b = b.rotate((0, 0, 0), (1, 0, 0), 180)
    bb = b.val().BoundingBox()
    return b.translate((-bb.center.x, -bb.center.y, -bb.zmin))


def main():
    out = Path(__file__).resolve().parent
    (out / "STL").mkdir(exist_ok=True)
    (out / "STEP").mkdir(exist_ok=True)
    for d in [float(a.replace(",", ".")) for a in sys.argv[1:]] or SREDNICE:
        for n, f in (("obejma-przod", obejma_przod), ("obejma-tyl", obejma_tyl)):
            b = do_druku(n, f(d))
            cq.exporters.export(b, str(out / "STL" / f"{n}-{d:g}mm.stl"), tolerance=0.05, angularTolerance=0.1)
            cq.exporters.export(b, str(out / "STEP" / f"{n}-{d:g}mm.step"))
    for n, f in (("wspornik", wspornik), ("plyta", plyta), ("oslona", oslona)):
        b = do_druku(n, f())
        cq.exporters.export(b, str(out / "STL" / f"{n}.stl"), tolerance=0.05, angularTolerance=0.1)
        cq.exporters.export(b, str(out / "STEP" / f"{n}.step"))
    a = cq.Assembly(name="uchwyt-kamery")
    for n, b in zlozenie().items():
        a.add(b, name=n)
    a.export(str(out / "STEP" / "zlozenie-24mm.step"))
    print("Zapisano pliki w", out)


if __name__ == "__main__":
    main()
