"""Ustawienia GRBL ($$). Wartość surowa to tysięczne części, bo sterownik podaje trzy miejsca po przecinku."""
from __future__ import annotations

from dataclasses import dataclass

from ..i18n import tr


@dataclass(frozen=True)
class GrblParam:
    addr: int
    group: str
    name: str
    unit: str = ""

    def to_ui(self, raw: int) -> float:
        return raw / 1000

    def to_raw(self, v: float) -> int:
        return round(v * 1000)


_L, _B, _S = tr("Laser"), tr("Bazowanie i krańcówki"), tr("Sterownik")
PARAMS = [
    GrblParam(30, _L, tr("Wartość S przy pełnej mocy")), GrblParam(31, _L, tr("Najmniejsza wartość S")),
    GrblParam(32, _L, tr("Tryb lasera (1 = włączony)")),
    GrblParam(20, _B, tr("Programowe granice pola (1 = włączone)")), GrblParam(21, _B, tr("Krańcówki zatrzymują maszynę")),
    GrblParam(22, _B, tr("Bazowanie (1 = włączone)")), GrblParam(23, _B, tr("Kierunek bazowania (bity)")),
    GrblParam(24, _B, tr("Bazowanie: dojazd dokładny"), "mm/min"), GrblParam(25, _B, tr("Bazowanie: szukanie"), "mm/min"),
    GrblParam(26, _B, tr("Bazowanie: opóźnienie czujnika"), "ms"), GrblParam(27, _B, tr("Odjazd od krańcówki"), "mm"),
    *(GrblParam(base + i, tr("Oś {letter}", letter=ax), name, unit) for i, ax in enumerate("XYZ") for base, name, unit in (
        (100, tr("Kroków na milimetr"), ""), (110, tr("Prędkość maksymalna"), "mm/min"),
        (120, tr("Przyspieszenie"), "mm/s²"), (130, tr("Zakres ruchu"), "mm"))),
    GrblParam(0, _S, tr("Długość impulsu kroku"), "µs"), GrblParam(1, _S, tr("Wyłączenie silników po"), "ms"),
    GrblParam(2, _S, tr("Odwrócenie sygnału kroku (bity)")), GrblParam(3, _S, tr("Odwrócenie kierunku osi (bity)")),
    GrblParam(4, _S, tr("Odwrócenie sygnału włączenia silników")), GrblParam(5, _S, tr("Odwrócenie krańcówek")),
    GrblParam(6, _S, tr("Odwrócenie sondy")), GrblParam(10, _S, tr("Zakres raportu stanu (bity)")),
    GrblParam(11, _S, tr("Odchyłka na zakręcie"), "mm"), GrblParam(12, _S, tr("Dokładność łuków"), "mm"),
    GrblParam(13, _S, tr("Raport w calach"))]
