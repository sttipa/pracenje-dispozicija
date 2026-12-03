from __future__ import annotations

import math
from typing import Any

from fastapi import Request

from . import db
from .konfiguracija import PREOSTALO_D, SORT_OPCIJE, SORT_SUMARIJA, SORT_TIE, SORT_ZADANO


def parametar(request: Request, ime: str) -> str:
    return request.query_params.get(ime, "").strip()


def cijeli_parametar(request: Request, ime: str) -> int | None:
    try:
        return int(parametar(request, ime))
    except ValueError:
        return None


def uvjet_like(tekst: str, stupci: list[str]) -> tuple[str, list[str]]:
    if not tekst:
        return "", []
    normalizirano = db.normaliziraj_tekst(tekst)
    normalizirano = (
        normalizirano.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    like = f"%{normalizirano}%"
    uvjet = " OR ".join(
        f"norm_tekst({stupac}) LIKE ? ESCAPE '\\'" for stupac in stupci
    )
    return f"({uvjet})", [like] * len(stupci)


def broj_stranice(request: Request) -> int:
    try:
        return max(1, int(request.query_params.get("stranica", "1")))
    except ValueError:
        return 1


def decimal_filter(request: Request, ime: str) -> float | None:
    tekst = request.query_params.get(ime, "").strip().replace(",", ".")
    if not tekst:
        return None
    try:
        vrijednost = float(tekst)
    except ValueError:
        return None
    if not math.isfinite(vrijednost) or vrijednost < 0:
        return None
    return vrijednost


def redoslijed(kljuc: str, sort: str, smjer: str, uloga: str) -> str:
    dopusteno = SORT_OPCIJE[kljuc]
    if uloga == "sumarija" and kljuc in SORT_SUMARIJA and sort not in SORT_SUMARIJA[kljuc]:
        sort = ""
    stupac = dopusteno.get(sort) if sort else None
    if stupac is None:
        return f"ORDER BY {SORT_ZADANO[kljuc]}"
    smjer_sql = "DESC" if smjer == "desc" else "ASC"
    return f"ORDER BY {stupac} {smjer_sql}, {SORT_TIE[kljuc]}"


def dispozicije_filteri(request: Request, scope_id: int | None) -> dict[str, Any]:
    pretraga = parametar(request, "pretraga")
    status = parametar(request, "dis_status")
    smjer = parametar(request, "dis_smjer")
    return {
        "dis_pretraga": parametar(request, "dis_pretraga") or pretraga,
        "dis_status": status if status in {"otvorena", "zatvorena"} else "",
        "dis_sumarija_id": scope_id if scope_id is not None else cijeli_parametar(request, "dis_sumarija_id"),
        "dis_min_kolicina": decimal_filter(request, "dis_min_kolicina"),
        "dis_sort": parametar(request, "dis_sort"),
        "dis_smjer": smjer if smjer in {"asc", "desc"} else "asc",
    }


def uvjeti_dispozicije(
    filteri_d: dict[str, Any], scope_id: int | None
) -> tuple[str, list[Any]]:
    uvjeti: list[str] = ["d.javna_nabava = 0"]
    parametri: list[Any] = []
    if scope_id is not None:
        uvjeti.append("d.sumarija_id = ?")
        parametri.append(scope_id)
    uvjet, dodatni = uvjet_like(
        filteri_d["dis_pretraga"], ["d.broj", "k.naziv", "s.naziv"]
    )
    if uvjet:
        uvjeti.append(uvjet)
        parametri.extend(dodatni)
    if filteri_d["dis_status"]:
        uvjeti.append("d.status = ?")
        parametri.append(filteri_d["dis_status"])
    if filteri_d["dis_min_kolicina"] is not None:
        uvjeti.append(f"{PREOSTALO_D} > ?")
        parametri.append(filteri_d["dis_min_kolicina"])
    if filteri_d["dis_sumarija_id"] is not None:
        uvjeti.append("d.sumarija_id = ?")
        parametri.append(filteri_d["dis_sumarija_id"])
    return ("WHERE " + " AND ".join(uvjeti) if uvjeti else ""), parametri


def jn_dispozicije_filteri(request: Request, scope_id: int | None) -> dict[str, Any]:
    status = parametar(request, "jnk_status")
    smjer = parametar(request, "jnk_smjer")
    return {
        "jnk_pretraga": parametar(request, "jnk_pretraga"),
        "jnk_sumarija_id": scope_id if scope_id is not None else cijeli_parametar(request, "jnk_sumarija_id"),
        "jnk_status": status if status in {"otvorena", "zatvorena"} else "",
        "jnk_sort": parametar(request, "jnk_sort"),
        "jnk_smjer": smjer if smjer in {"asc", "desc"} else "asc",
    }


def otpreme_filteri(request: Request, prefiks: str) -> dict[str, Any]:
    ponistena = parametar(request, f"{prefiks}_ponistena")
    smjer = parametar(request, f"{prefiks}_smjer")
    return {
        f"{prefiks}_pretraga": parametar(request, f"{prefiks}_pretraga")
        or parametar(request, "pretraga"),
        f"{prefiks}_ponistena": ponistena if ponistena in {"0", "1"} else "",
        f"{prefiks}_min_kolicina": decimal_filter(request, f"{prefiks}_min_kolicina"),
        f"{prefiks}_sort": parametar(request, f"{prefiks}_sort"),
        f"{prefiks}_smjer": smjer if smjer in {"asc", "desc"} else "asc",
    }


def uvjeti_otpreme(
    filteri_o: dict[str, Any], scope_id: int | None, prefiks: str, kljuc: str
) -> tuple[str, list[Any]]:
    uvjeti = (
        ["d.javna_nabava = 0"]
        if kljuc == "otpreme"
        else ["d.javna_nabava = 1", "d.jn_id IS NOT NULL"]
    )
    parametri: list[Any] = []
    if scope_id is not None:
        uvjeti.append("d.sumarija_id = ?")
        parametri.append(scope_id)
    uvjet, dodatni = uvjet_like(
        filteri_o[f"{prefiks}_pretraga"],
        ["o.broj_popratnice", "d.broj", "k.naziv", "s.naziv", "v.kod", "kl.kod"],
    )
    if uvjet:
        uvjeti.append(uvjet)
        parametri.extend(dodatni)
    if filteri_o[f"{prefiks}_ponistena"]:
        uvjeti.append("o.ponistena = ?")
        parametri.append(int(filteri_o[f"{prefiks}_ponistena"]))
    if filteri_o[f"{prefiks}_min_kolicina"] is not None:
        uvjeti.append("o.kolicina > ?")
        parametri.append(filteri_o[f"{prefiks}_min_kolicina"])
    return ("WHERE " + " AND ".join(uvjeti)), parametri
