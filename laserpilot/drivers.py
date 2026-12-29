"""Wybór generatora zadań według rodzaju sterownika z profilu urządzenia."""
from __future__ import annotations

from .core.devices import Device
from .core.job import JobOptions, z_moves
from .core.planner import Plan
from .gcc import spirit
from .grbl import gcode
from .i18n import tr
from .lihuiyu import egv
from .ruida import rdfile

_OTHER = {"gcc": spirit, "grbl": gcode, "m2": egv}


def build_job(plan: Plan, dev: Device, opt: JobOptions) -> list[bytes]:
    return _OTHER.get(dev.kind, rdfile).build_job(plan, dev, opt)


def frame_job(bbox, dev: Device, opt: JobOptions, hull=None) -> list[bytes]:
    if dev.kind in _OTHER:
        return _OTHER[dev.kind].frame_job(bbox, dev, opt, hull)
    return rdfile.frame_job(bbox, dev, opt, hull, dev.frame_speed)


def notes(plan: Plan, dev: Device) -> list[str]:
    """Uwagi do pokazania przed startem, zależne od sterownika."""
    out = _z_notes(plan, dev)
    if dev.kind == "grbl":
        return out + _grbl_notes(plan, dev)
    if dev.kind == "m2":
        return out + _m2_notes(plan, dev)
    if dev.kind != "gcc":
        if any(o.cut.laser3 or o.cut.laser4 for o in plan.ops) and dev.lasers > 2:
            out.append(tr("Lasery 3 i 4 nie były jeszcze sprawdzone na prawdziwej maszynie. Pierwszą próbę zrób na "
                          "odpadzie z małą mocą."))
        return out
    if any(o.cut.speed > dev.max_speed * 1.0005 for o in plan.ops):
        out.append(tr("Prędkość niektórych warstw przekracza 100 % możliwości maszyny i zostanie "
                      "ograniczona."))
    if dev.gcc_raster and any(o.kind == "hscan" for o in plan.ops):
        out.append(tr("Grawerowanie rastrem na laserach GCC nie było jeszcze sprawdzone na prawdziwej "
                      "maszynie. Pierwszą próbę zrób na odpadzie z małą mocą."))
    return out


def _z_notes(plan: Plan, dev: Device) -> list[str]:
    if not any(o.cut.z_offset or o.cut.z_step for o in plan.ops):
        return []
    if not dev.job_z:
        return [tr("Zmiana wysokości osi Z zostanie pominięta: ten sterownik jej nie obsługuje.")
                if dev.kind in ("gcc", "m2")
                else tr("Zmiana wysokości osi Z zostanie pominięta: w Urządzeniach oś Z jest wyłączona.")]
    z = z_moves(plan, dev)
    if z is None:
        return []
    up, down = (z[1], -z[0]) if dev.z_table else (-z[0], z[1])
    what = tr("stół") if dev.z_table else tr("głowica")
    return [tr("W trakcie zadania {a} przesunie się najwyżej o {b:g} mm w górę i {c:g} mm w dół, a na końcu wróci. "
               "Sprawdź przyciskiem Z+, czy rusza się w górę, i czy głowica w nic nie uderzy.",
               a=what, b=round(up, 3) + 0.0, c=round(down, 3) + 0.0)]


def _m2_notes(plan: Plan, dev: Device) -> list[str]:
    out, lit = [], [o for o in plan.ops if o.cut.laser1 and o.cut.max_power > 0]
    if dev.m2_power == "knob" and lit:
        if len({round(o.cut.max_power * o.power_scale, 1) for o in lit}) > 1:
            out.append(tr("Ta płytka nie zmienia mocy, więc wszystkie warstwy pójdą z mocą ustawioną pokrętłem na "
                          "maszynie. Różną moc dają impulsy lasera (Urządzenia → Maszyna → Moc)."))
        elif any(o.gray for o in lit):
            out.append(tr("Odcienie szarości i stożek wymagają zmiany mocy, a tu ustawia ją pokrętło na maszynie. Wybierz "
                          "rozpraszanie (dithering) albo impulsy lasera (Urządzenia → Maszyna → Moc)."))
    if any(o.kind == "vector" and o.cut.speed > egv.SAFE_VECTOR for o in plan.ops):
        out.append(tr("Cięcie szybsze niż {a:g} mm/s może gubić kroki na zakrętach.", a=egv.SAFE_VECTOR))
    if any(o.cut.on_delay or o.cut.off_delay for o in plan.ops):
        out.append(tr("Opóźnienia włączenia i wyłączenia lasera zostaną pominięte: ta płytka ich nie obsługuje."))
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
