"""Wspólne dla wszystkich sterowników: opcje zadania i błąd „nie da się wykonać”."""
from __future__ import annotations

from dataclasses import dataclass

from ..i18n import tr


class JobError(Exception):
    """Zadania nie da się bezpiecznie wykonać."""


class LinkError(Exception):
    """Błąd połączenia ze sterownikiem (tekst dla użytkownika)."""


class Aborted(Exception):
    """Transmisja przerwana przez użytkownika."""


@dataclass
class JobOptions:
    start_from: str = "absolute"             # absolute | current | origin
    anchor: tuple[float, float] | None = None    # punkt dokumentu = pozycja głowicy (tryby względne)
    moves_only: bool = False                 # same przejazdy bez lasera (ramka)
    check_bounds: bool = True
    name: str = ""                           # nazwa zadania pokazywana na maszynie (GCC)
    at: tuple[float, float] | None = None    # położenie tego punktu na stole (GRBL liczy je w programie)


def z_depth(op, k: int = 0) -> float:
    """O ile niżej ma być ognisko w przejściu k tej operacji [mm]."""
    return op.cut.z_offset + (op.first_pass + k) * op.cut.z_step


def z_moves(plan, dev, opt: JobOptions | None = None) -> tuple[float, float] | None:
    """Najmniejsze i największe zagłębienie ogniska w zadaniu. None, gdy oś Z ma stać."""
    if not dev.job_z or (opt and opt.moves_only):
        return None
    d = [z_depth(o, k) for o in plan.ops for k in (0, max(1, o.passes) - 1)]
    lo, hi = min([0.0, *d]), max([0.0, *d])
    if hi - lo < 0.0005:
        return None
    for o in plan.ops:
        far = max(abs(z_depth(o, k)) for k in (0, max(1, o.passes) - 1))
        if far > dev.z_range + 1e-6:
            raise JobError(tr("Warstwa {a}: oś Z musiałaby się przesunąć o {b:g} mm, a limit w Urządzeniach to "
                              "{c:g} mm.", a=o.name, b=round(far, 3), c=dev.z_range))
    return lo, hi
