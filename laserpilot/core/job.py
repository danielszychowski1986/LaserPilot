"""Wspólne dla wszystkich sterowników: opcje zadania i błąd „nie da się wykonać”."""
from __future__ import annotations

from dataclasses import dataclass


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
