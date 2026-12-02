from __future__ import annotations

import csv
from io import StringIO
from typing import Any


def csv_celija(vrijednost: Any) -> str:
    if vrijednost is None:
        return ""
    if isinstance(vrijednost, bool):
        return "DA" if vrijednost else "NE"
    tekst = str(vrijednost)
    if tekst[:1] in {"=", "+", "-", "@"}:
        try:
            float(tekst)
        except ValueError:
            return "'" + tekst
    return tekst


def izvezi_csv(redovi: list[dict[str, Any]]) -> bytes:
    izlaz = StringIO()
    pisac = csv.writer(izlaz, delimiter=";", lineterminator="\r\n")
    if redovi:
        stupci = list(redovi[0].keys())
        pisac.writerow(stupci)
        for red in redovi:
            pisac.writerow([csv_celija(red.get(stupac)) for stupac in stupci])
    else:
        pisac.writerow(["Nema podataka za odabrane filtre."])
    return ("\ufeff" + izlaz.getvalue()).encode("utf-8")
