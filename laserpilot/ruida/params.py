"""Tabela parametrów sterownika (pamięć odczytywana poleceniem DA 00).

unit: 'mm' -> µm, 'mm/s' i 'mm/s²' -> tysięczne, '%' -> 14 bitów, 'raw' -> bez przeliczania.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..i18n import tr


@dataclass(frozen=True)
class Param:
    addr: int
    group: str
    name: str
    unit: str = "raw"

    def to_ui(self, raw: int) -> float:
        if self.unit in ("mm", "mm/s", "mm/s²", "kHz"):
            return raw / 1000
        if self.unit == "%":
            return round(raw * 100 / 16383, 2)
        return raw

    def to_raw(self, v: float) -> int:
        if self.unit in ("mm", "mm/s", "mm/s²", "kHz"):
            return round(v * 1000)
        if self.unit == "%":
            return round(v * 16383 / 100)
        return int(v)


def _axis(letter: str, base: int) -> list[Param]:
    g = tr("Oś {letter}", letter=letter)
    return [
        Param(base + 0x0, g, tr("Flagi sterowania osią (bity)")),
        Param(base + 0x1, g, tr("Długość kroku (surowa)")),
        Param(base + 0x3, g, tr("Prędkość maksymalna"), "mm/s"),
        Param(base + 0x4, g, tr("Prędkość startowa"), "mm/s"),
        Param(base + 0x5, g, tr("Przyspieszenie maksymalne"), "mm/s²"),
        Param(base + 0x6, g, tr("Zakres ruchu"), "mm"),
        Param(base + 0x7, g, tr("Klawisze: prędkość startowa"), "mm/s"),
        Param(base + 0x8, g, tr("Klawisze: przyspieszenie"), "mm/s²"),
        Param(base + 0x9, g, tr("Przyspieszenie zatrzymania awaryjnego"), "mm/s²"),
        Param(base + 0xA, g, tr("Przesunięcie bazy"), "mm"),
        Param(base + 0xB, g, tr("Luz (backlash)"), "mm"),
    ]


PARAMS: list[Param] = [
    *_axis("X", 0x0020), *_axis("Y", 0x0030), *_axis("Z", 0x0040), *_axis("U", 0x0050),
    Param(0x0010, tr("Laser"), tr("Tryb sterowania systemu")),
    Param(0x0011, tr("Laser"), tr("Częstotliwość PWM lasera 1")),
    Param(0x0012, tr("Laser"), tr("Moc minimalna lasera 1"), "%"),
    Param(0x0013, tr("Laser"), tr("Moc maksymalna lasera 1"), "%"),
    Param(0x0016, tr("Laser"), tr("Tłumienie lasera")),
    Param(0x0017, tr("Laser"), tr("Częstotliwość PWM lasera 2")),
    Param(0x0018, tr("Laser"), tr("Moc minimalna lasera 2"), "%"),
    Param(0x0019, tr("Laser"), tr("Moc maksymalna lasera 2"), "%"),
    Param(0x001A, tr("Laser"), tr("Częstotliwość czuwania lasera 1")),
    Param(0x001B, tr("Laser"), tr("Impuls czuwania lasera 1")),
    Param(0x0004, tr("System"), tr("Włączone wejścia/wyjścia (bity)")),
    Param(0x0005, tr("System"), tr("Prędkość jałowa G0"), "mm/s"),
    Param(0x000B, tr("System"), tr("Plamka grawerowania")),
    Param(0x000C, tr("System"), tr("Prędkość bazowania"), "mm/s"),
    Param(0x000E, tr("System"), tr("Prędkość pionowa grawerowania"), "mm/s"),
    Param(0x0200, tr("Praca"), tr("Ustawienia systemowe (bity)")),
    Param(0x0201, tr("Praca"), tr("Prędkość na zakręcie"), "mm/s"),
    Param(0x0202, tr("Praca"), tr("Przyspieszenie cięcia"), "mm/s²"),
    Param(0x0203, tr("Praca"), tr("Opóźnienie G0")),
    Param(0x0209, tr("Praca"), tr("Przyspieszenie na zakręcie"), "mm/s²"),
    Param(0x020A, tr("Praca"), tr("Przyspieszenie jałowe"), "mm/s²"),
    Param(0x020E, tr("Praca"), tr("Głębokość ogniskowania"), "mm"),
    Param(0x021A, tr("Praca"), tr("Współczynnik przyspieszenia")),
    Param(0x021B, tr("Praca"), tr("Współczynnik zakrętu")),
    Param(0x021C, tr("Praca"), tr("Współczynnik przyspieszenia G0")),
    Param(0x021F, tr("Obrotnica"), tr("Impulsy na obrót")),
    Param(0x0221, tr("Obrotnica"), tr("Średnica"), "mm"),
    Param(0x0224, tr("Grawerowanie"), tr("X: prędkość minimalna"), "mm/s"),
    Param(0x0225, tr("Grawerowanie"), tr("X: przyspieszenie"), "mm/s²"),
    Param(0x0234, tr("Grawerowanie"), tr("Y: prędkość minimalna"), "mm/s"),
    Param(0x0235, tr("Grawerowanie"), tr("Y: przyspieszenie"), "mm/s²"),
    Param(0x0237, tr("Grawerowanie"), tr("Współczynnik przyspieszenia")),
    Param(0x0231, tr("Klawisze"), tr("Prędkość szybka"), "mm/s"),
    Param(0x0232, tr("Klawisze"), tr("Prędkość wolna"), "mm/s"),
]

INFO = [
    Param(0x0401, tr("Liczniki"), tr("Łączny czas włączenia [s]")),
    Param(0x0402, tr("Liczniki"), tr("Łączny czas pracy [s]")),
    Param(0x0403, tr("Liczniki"), tr("Liczba wykonanych zadań")),
    Param(0x0408, tr("Liczniki"), tr("Czas poprzedniego zadania [ms]")),
    Param(0x0411, tr("Liczniki"), tr("Łączny czas świecenia lasera [s]")),
]
