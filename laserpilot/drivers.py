"""Wybór generatora zadań według rodzaju sterownika z profilu urządzenia."""
from __future__ import annotations

from .core.devices import Device
from .core.job import JobOptions
from .core.planner import Plan
from .gcc import spirit
from .grbl import gcode
from .i18n import tr
from .ruida import rdfile


def build_job(plan: Plan, dev: Device, opt: JobOptions) -> list[bytes]:
    return {"gcc": spirit, "grbl": gcode}.get(dev.kind, rdfile).build_job(plan, dev, opt)


def frame_job(bbox, dev: Device, opt: JobOptions, hull=None) -> list[bytes]:
    if dev.kind in ("gcc", "grbl"):
        return (spirit if dev.kind == "gcc" else gcode).frame_job(bbox, dev, opt, hull)
    return rdfile.frame_job(bbox, dev, opt, hull, dev.frame_speed)


def notes(plan: Plan, dev: Device) -> list[str]:
    """Uwagi do pokazania przed startem, zależne od sterownika."""
    if dev.kind == "grbl":
        return _grbl_notes(plan, dev)
    if dev.kind != "gcc":
        return []
    out = []
    if any(o.cut.speed > dev.max_speed * 1.0005 for o in plan.ops):
        out.append(tr("Prędkość niektórych warstw przekracza 100 % możliwości maszyny i zostanie "
                      "ograniczona."))
    if dev.gcc_raster and any(o.kind == "hscan" for o in plan.ops):
        out.append(tr("Grawerowanie rastrem na laserach GCC nie było jeszcze sprawdzone na prawdziwej "
                      "maszynie. Pierwszą próbę zrób na odpadzie z małą mocą."))
    return out


def _grbl_notes(plan: Plan, dev: Device) -> list[str]:
    out = []
    if dev.grbl_vmax and any(o.cut.speed > dev.grbl_vmax * 1.0005 for o in plan.ops):
        out.append(tr("Prędkość niektórych warstw przekracza możliwości maszyny ({a:g} mm/s) i zostanie "
                      "ograniczona.", a=dev.grbl_vmax))
    need = gcode.bytes_per_second(plan, dev)
    if dev.link == "usb" and need > dev.baud / 10 * 0.9:
        out.append(tr("Ten obraz wymaga szybszego łącza niż {a} b/s, więc głowica może zwalniać. Zmniejsz "
                      "prędkość albo zwiększ odstęp linii.", a=dev.baud))
    return out
