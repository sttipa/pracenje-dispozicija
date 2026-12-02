from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

from . import auth

KOMERCIJALNI_ZAPISI = {"ugovori", "dispozicije", "blokade"}
JN_SUMARIJSKI_ZAPISI = {"jn_popratnice"}
JN_KOMERCIJALNI_ZAPISI = {"jn", "javno_nadmetanje"}


def provjeri_pokretanje(request: Request) -> None:
    greska = getattr(request.app.state, "db_greska", None)
    if greska is None:
        return
    status = greska[0]
    if status == 503:
        raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.")
    raise HTTPException(500, "Baza nije ispravno inicijalizirana.")


def trazena_prijava(request: Request):
    korisnik = auth.trenutni_korisnik(request)
    if korisnik is None:
        return None, RedirectResponse("/prijava", status_code=303)
    return korisnik, None


def smije_pisati(
    korisnik: dict[str, Any], kljuc: str, zapis: dict[str, Any] | None = None
) -> tuple[bool, str]:
    uloga = korisnik["uloga"]
    if kljuc in JN_SUMARIJSKI_ZAPISI:
        if uloga != "sumarija":
            return False, "JN popratnice upisuje matična šumarija."
        if zapis is not None and zapis["sumarija_id"] != korisnik["sumarija_id"]:
            return False, "Ova JN popratnica pripada drugoj šumariji."
        return True, ""
    if uloga == "admin":
        return True, ""
    if kljuc in JN_KOMERCIJALNI_ZAPISI:
        if uloga in {"komercijala", "voditelj"}:
            return True, ""
        if kljuc == "javno_nadmetanje":
            return False, "JN dispozicije upisuje VOD, KOM ili ADM."
        return False, "JN_STANJE mogu pisati samo komercijala, voditelj i admin."
    if kljuc == "javno_nadmetanje":
        return False, "JN dispozicije upisuje VOD, KOM ili ADM."
    if kljuc in KOMERCIJALNI_ZAPISI:
        if uloga in {"komercijala", "voditelj"}:
            return True, ""
        return False, "Dispozicije i ugovore mogu pisati samo komercijala, voditelj i admin."
    if kljuc == "otpreme":
        if uloga != "sumarija":
            return False, "Popratnice upisuje samo matična šumarija ili admin."
        if zapis is not None and zapis["sumarija_id"] != korisnik["sumarija_id"]:
            return False, "Ova popratnica pripada drugoj šumariji."
        return True, ""
    return False, "Nemaš pravo na ovu radnju."
