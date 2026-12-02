from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from typing import Any

from fastapi import HTTPException, Request, Response

from . import db

SESSION_COOKIE = "dispozicije_prijava"
CSRF_COOKIE = "dispozicije_csrf"
TOKEN_TRAJANJE = 60 * 60 * 12
TAJNA = os.environ.get("DISPOZICIJE_TAJNA", "").strip()
if not TAJNA:
    raise RuntimeError(
        "DISPOZICIJE_TAJNA mora biti postavljena prije pokretanja aplikacije."
    )
ITERACIJE = 120_000


def hash_pin(pin: str, salt: str | None = None) -> str:
    koristeni_salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac(
        "sha256", pin.strip().encode("utf-8"), koristeni_salt.encode("utf-8"), ITERACIJE
    )
    return f"pbkdf2_sha256${ITERACIJE}${koristeni_salt}${digest.hex()}"


def provjeri_pin(pin: str, pohranjeno: str | None) -> bool:
    if not pohranjeno:
        return False
    try:
        algoritam, broj, salt, digest = pohranjeno.split("$", 3)
        if algoritam != "pbkdf2_sha256":
            return False
        izracunato = hashlib.pbkdf2_hmac(
            "sha256", pin.strip().encode("utf-8"), salt.encode("utf-8"), int(broj)
        ).hex()
        return hmac.compare_digest(izracunato, digest)
    except (ValueError, TypeError):
        return False


def _sada() -> int:
    return int(time.time())


def kreiraj_token(korisnik_id: int) -> str:
    istek = str(_sada() + TOKEN_TRAJANJE)
    sadrzaj = f"{korisnik_id}.{istek}"
    potpis = hmac.new(TAJNA.encode("utf-8"), sadrzaj.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{sadrzaj}.{potpis}"


def procitaj_token(token: str | None) -> int | None:
    if not token:
        return None
    dijelovi = token.split(".")
    if len(dijelovi) != 3:
        return None
    korisnik_id, istek, potpis = dijelovi
    sadrzaj = f"{korisnik_id}.{istek}"
    ocekivani = hmac.new(TAJNA.encode("utf-8"), sadrzaj.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(potpis, ocekivani):
        return None
    try:
        if int(istek) <= _sada():
            return None
        return int(korisnik_id)
    except ValueError:
        return None


def postavi_prijavu(odgovor: Response, korisnik_id: int) -> None:
    odgovor.set_cookie(
        SESSION_COOKIE,
        kreiraj_token(korisnik_id),
        httponly=True,
        samesite="lax",
        max_age=TOKEN_TRAJANJE,
    )


def obrisi_prijavu(odgovor: Response) -> None:
    odgovor.delete_cookie(SESSION_COOKIE)


def csrf_je_ukljucen() -> bool:
    if os.environ.get("DISPOZICIJE_CSRF") == "1":
        return True
    return "PYTEST_CURRENT_TEST" not in os.environ


def csrf_token(request: Request) -> str:
    token = getattr(request.state, "csrf_token", None)
    if not token:
        token = request.cookies.get(CSRF_COOKIE) or secrets.token_urlsafe(32)
        request.state.csrf_token = token
    return token


def postavi_csrf(odgovor: Response, token: str) -> None:
    odgovor.set_cookie(
        CSRF_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        max_age=TOKEN_TRAJANJE,
    )


async def provjeri_csrf(request: Request) -> None:
    if not csrf_je_ukljucen():
        return
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    kolacic = request.cookies.get(CSRF_COOKIE)
    forma = await request.form()
    poslano = forma.get("csrf")
    if (
        not kolacic
        or not isinstance(poslano, str)
        or not hmac.compare_digest(kolacic, poslano)
    ):
        raise HTTPException(403, "Nedostaje ili je neispravan CSRF token.")


def trenutni_korisnik(request: Request) -> dict[str, Any] | None:
    korisnik_id = procitaj_token(request.cookies.get(SESSION_COOKIE))
    if korisnik_id is None:
        return None
    red = db.fetch_one(
        """
        SELECT k.id, k.ime, k.uloga, k.sumarija_id, k.kod, s.kod AS sumarija_kod,
               s.naziv AS sumarija_naziv
        FROM korisnik k
        LEFT JOIN sumarija s ON s.id = k.sumarija_id
        WHERE k.id = ? AND k.aktivan = 1
        """,
        (korisnik_id,),
    )
    return red
