from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from . import auth, db

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))


def _korisnici_za_prijavu() -> list[dict[str, str]]:
    redovi = db.fetch_all(
        """
        SELECT k.kod, k.ime, k.uloga, s.naziv AS sumarija_naziv
        FROM korisnik k
        LEFT JOIN sumarija s ON s.id = k.sumarija_id
        WHERE k.aktivan = 1 AND k.kod IS NOT NULL
        ORDER BY CASE k.uloga WHEN 'admin' THEN 0 WHEN 'komercijala' THEN 1
                 WHEN 'voditelj' THEN 2 ELSE 3 END, k.kod
        """
    )
    return [
        {
            "value": red["kod"],
            "label": (
                f"{red['kod']} — {red['sumarija_naziv']}"
                if red["uloga"] == "sumarija"
                else f"{red['kod']} — {red['ime']}"
            ),
        }
        for red in redovi
    ]


def _prikazi_prijavu(request: Request, greska: str, status_code: int = 400):
    return templates.TemplateResponse(
        request=request,
        name="prijava.html",
        context={
            "korisnici": _korisnici_za_prijavu(),
            "greska": greska,
        },
        status_code=status_code,
    )


def _audit_prijava(korisnik_id: int, radnja: str, opis: str | None = None) -> None:
    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO audit "
                "(entitet, entitet_id, radnja, opis, korisnik_id, datum) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "korisnik",
                    korisnik_id,
                    radnja,
                    opis,
                    korisnik_id,
                    date.today().isoformat(),
                ),
            )


@router.get("/prijava")
def prijava(request: Request, greska: str | None = None):
    return templates.TemplateResponse(
        request=request,
        name="prijava.html",
        context={
            "korisnici": _korisnici_za_prijavu(),
            "greska": greska,
        },
    )


@router.post("/prijava")
async def prijavi_se(request: Request):
    forma = await request.form()
    kod = str(forma.get("kod", "")).strip()
    pin = str(forma.get("pin", "")).strip()
    korisnik: Any = db.fetch_one(
        "SELECT id, ime, pin_hash FROM korisnik WHERE upper(trim(kod)) = upper(?) AND aktivan = 1",
        (kod,),
    )

    if korisnik is not None:
        korisnik_id = int(korisnik["id"])
        preostalo = auth.je_zakljucan(korisnik_id)
        if preostalo > 0:
            _audit_prijava(korisnik_id, "blokirana prijava", f"Lockout još {preostalo} s")
            minuta = max(1, (preostalo + 59) // 60)
            return _prikazi_prijavu(
                request,
                f"Previše neuspjelih pokušaja. Pokušajte ponovno za {minuta} min.",
                status_code=429,
            )

    if korisnik is None or not auth.provjeri_pin(pin, korisnik["pin_hash"]):
        if korisnik is not None:
            korisnik_id = int(korisnik["id"])
            neuspjeli, lockout = auth.zabiljezi_neuspjeh(korisnik_id)
            _audit_prijava(korisnik_id, "neuspjela prijava", f"Neuspjeli pokušaj {neuspjeli}")
            if lockout > 0:
                _audit_prijava(
                    korisnik_id,
                    "zaključan račun",
                    f"Lockout {lockout} s nakon {neuspjeli} pokušaja",
                )
                minuta = max(1, (lockout + 59) // 60)
                return _prikazi_prijavu(
                    request,
                    f"Previše neuspjelih pokušaja. Račun je zaključan na {minuta} min.",
                    status_code=429,
                )
        return _prikazi_prijavu(request, "Neispravna šifra ili PIN.", status_code=400)

    auth.ocisti_pokusaje(int(korisnik["id"]))
    odgovor = RedirectResponse("/radni", status_code=303)
    auth.postavi_prijavu(odgovor, int(korisnik["id"]))
    return odgovor


@router.post("/odjava")
def odjavi_se():
    odgovor = RedirectResponse("/prijava", status_code=303)
    auth.obrisi_prijavu(odgovor)
    return odgovor
