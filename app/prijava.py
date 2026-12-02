from __future__ import annotations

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
    if korisnik is None or not auth.provjeri_pin(pin, korisnik["pin_hash"]):
        return templates.TemplateResponse(
            request=request,
            name="prijava.html",
            context={
                "korisnici": _korisnici_za_prijavu(),
                "greska": "Neispravna šifra ili PIN.",
            },
            status_code=400,
        )
    odgovor = RedirectResponse("/radni", status_code=303)
    auth.postavi_prijavu(odgovor, int(korisnik["id"]))
    return odgovor


@router.post("/odjava")
def odjavi_se():
    odgovor = RedirectResponse("/prijava", status_code=303)
    auth.obrisi_prijavu(odgovor)
    return odgovor
