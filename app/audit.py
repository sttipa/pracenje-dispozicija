from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from . import auth, db

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))

STRANICA = 100


def _samo_admin(request: Request):
    korisnik = auth.trenutni_korisnik(request)
    if korisnik is None:
        return None, RedirectResponse("/prijava", status_code=303)
    if korisnik["uloga"] != "admin":
        raise HTTPException(403, "Pregled audita dostupan je samo administratoru.")
    return korisnik, None


def _url_stranice(filteri: dict[str, str], stranica: int) -> str:
    parametri = {kljuc: vrijednost for kljuc, vrijednost in filteri.items() if vrijednost}
    parametri["stranica"] = stranica
    return "/audit?" + urlencode(parametri)


@router.get("/audit")
def pregled_audita(request: Request):
    korisnik, odgovor = _samo_admin(request)
    if odgovor is not None:
        return odgovor

    upit = request.query_params
    filteri = {
        "entitet": (upit.get("entitet") or "").strip(),
        "radnja": (upit.get("radnja") or "").strip(),
        "korisnik_id": (upit.get("korisnik_id") or "").strip(),
        "datum_od": (upit.get("datum_od") or "").strip(),
        "datum_do": (upit.get("datum_do") or "").strip(),
        "q": (upit.get("q") or "").strip(),
    }
    try:
        stranica = max(1, int(upit.get("stranica") or 1))
    except (TypeError, ValueError):
        stranica = 1

    uvjeti: list[str] = []
    parametri: list[object] = []
    if filteri["entitet"]:
        uvjeti.append("a.entitet = ?")
        parametri.append(filteri["entitet"])
    if filteri["radnja"]:
        uvjeti.append("a.radnja = ?")
        parametri.append(filteri["radnja"])
    if filteri["korisnik_id"].isdigit():
        uvjeti.append("a.korisnik_id = ?")
        parametri.append(int(filteri["korisnik_id"]))
    if filteri["datum_od"]:
        uvjeti.append("a.datum >= ?")
        parametri.append(filteri["datum_od"])
    if filteri["datum_do"]:
        uvjeti.append("a.datum <= ?")
        parametri.append(filteri["datum_do"])
    if filteri["q"]:
        uvjeti.append("(a.opis LIKE ? OR a.entitet LIKE ? OR a.radnja LIKE ?)")
        parametri.extend([f"%{filteri['q']}%"] * 3)
    where = ("WHERE " + " AND ".join(uvjeti)) if uvjeti else ""

    with db.connect() as conn:
        ukupno = int(
            conn.execute(f"SELECT COUNT(*) FROM audit a {where}", parametri).fetchone()[0]
        )
    ukupno_stranica = max(1, (ukupno + STRANICA - 1) // STRANICA)
    stranica = min(stranica, ukupno_stranica)
    offset = (stranica - 1) * STRANICA

    zapisi = db.fetch_all(
        f"""
        SELECT a.id, a.entitet, a.entitet_id, a.radnja, a.opis, a.datum,
               a.korisnik_id, k.ime AS korisnik_ime, k.kod AS korisnik_kod
        FROM audit a
        LEFT JOIN korisnik k ON k.id = a.korisnik_id
        {where}
        ORDER BY a.datum DESC, a.id DESC
        LIMIT ? OFFSET ?
        """,
        (*parametri, STRANICA, offset),
    )
    entiteti = [
        red["entitet"]
        for red in db.fetch_all("SELECT DISTINCT entitet FROM audit ORDER BY entitet")
    ]
    radnje = [
        red["radnja"]
        for red in db.fetch_all("SELECT DISTINCT radnja FROM audit ORDER BY radnja")
    ]
    korisnici = db.fetch_all("SELECT id, ime, kod FROM korisnik ORDER BY ime")

    return templates.TemplateResponse(
        request=request,
        name="audit.html",
        context={
            "zapisi": zapisi,
            "filteri": filteri,
            "entiteti": entiteti,
            "radnje": radnje,
            "korisnici": korisnici,
            "ukupno": ukupno,
            "stranica": stranica,
            "ukupno_stranica": ukupno_stranica,
            "prethodna_url": (
                _url_stranice(filteri, stranica - 1) if stranica > 1 else None
            ),
            "sljedeca_url": (
                _url_stranice(filteri, stranica + 1)
                if stranica < ukupno_stranica
                else None
            ),
        },
    )
