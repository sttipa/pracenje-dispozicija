from __future__ import annotations

import math
import re
from datetime import date
from typing import Any

DATUM_OBRAZAC = re.compile(r"\d{4}-\d{2}-\d{2}")
TRUTHY = {"1", "on", "true", "yes", "da"}
FALSY = {"0", "off", "false", "no", "ne", ""}


def tekst(forma: Any, ime: str, natpis: str, obavezan: bool = True) -> str | None:
    sirovo = forma.get(ime)
    if sirovo is None:
        if obavezan:
            raise ValueError(f"{natpis} je obavezno polje.")
        return None
    if not isinstance(sirovo, str):
        raise ValueError(f"{natpis} mora biti tekstno polje.")
    tekst = sirovo.strip()
    if not tekst and obavezan:
        raise ValueError(f"{natpis} je obavezno polje.")
    return tekst or None


def broj(
    forma: Any, ime: str, natpis: str, obavezan: bool = True, cijeli: bool = False
) -> int | float | None:
    vrijednost_teksta = tekst(forma, ime, natpis, obavezan)
    if vrijednost_teksta is None:
        return None
    try:
        vrijednost = float(vrijednost_teksta.replace(",", "."))
    except ValueError as exc:
        raise ValueError(f"{natpis} mora biti broj.") from exc
    if not math.isfinite(vrijednost) or vrijednost <= 0:
        raise ValueError(f"{natpis} mora biti pozitivan broj.")
    if cijeli:
        if not vrijednost.is_integer():
            raise ValueError(f"{natpis} mora biti cijeli broj.")
        vrijednost = int(vrijednost)
        if not 2000 <= vrijednost <= 2100:
            raise ValueError(f"{natpis} mora biti između 2000. i 2100.")
    return vrijednost


def iznos(forma: Any, ime: str, natpis: str) -> float:
    vrijednost_teksta = tekst(forma, ime, natpis)
    if vrijednost_teksta is None:
        raise ValueError(f"{natpis} je obavezno polje.")
    try:
        vrijednost = float(vrijednost_teksta.replace(",", "."))
    except ValueError as exc:
        raise ValueError(f"{natpis} mora biti broj.") from exc
    if not math.isfinite(vrijednost) or vrijednost == 0:
        raise ValueError(f"{natpis} mora biti različit od nule.")
    return round(vrijednost, 2)


def datum(forma: Any, ime: str, natpis: str, obavezan: bool = True) -> str | None:
    vrijednost_teksta = tekst(forma, ime, natpis, obavezan)
    if vrijednost_teksta is None:
        return None
    if not DATUM_OBRAZAC.fullmatch(vrijednost_teksta):
        raise ValueError(f"{natpis} mora biti datum u obliku GGGG-MM-DD.")
    try:
        date.fromisoformat(vrijednost_teksta)
    except ValueError as exc:
        raise ValueError(f"{natpis} nije stvarni datum.") from exc
    return vrijednost_teksta


def checkbox(forma: Any, ime: str) -> int:
    sirovo = forma.get(ime)
    if sirovo is None:
        return 0
    if not isinstance(sirovo, str):
        raise ValueError("Zastavica mora imati ispravnu vrijednost.")
    normalizirano = sirovo.strip().lower()
    if normalizirano in TRUTHY:
        return 1
    if normalizirano in FALSY:
        return 0
    raise ValueError("Zastavica ima nepoznatu vrijednost.")
