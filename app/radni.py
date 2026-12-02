from __future__ import annotations

import csv
import math
import os
import re
import secrets
import sqlite3
import unicodedata
from datetime import date, datetime
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import reportlab
from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from . import auth, db
from .uvoz import uvozi_kupce_i_ugovore

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))

_FONT_DIR = Path(reportlab.__file__).parent / "fonts"
for _ime_fonta, _datoteka_fonta in (("Vera", "Vera.ttf"), ("VeraBold", "VeraBd.ttf")):
    if _ime_fonta not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(_ime_fonta, str(_FONT_DIR / _datoteka_fonta)))

DATUM_OBRAZAC = re.compile(r"\d{4}-\d{2}-\d{2}")
TRUTHY = {"1", "on", "true", "yes", "da"}
FALSY = {"0", "off", "false", "no", "ne", ""}
MAX_DOKUMENT_BAJTOVA = 20 * 1024 * 1024

TIP_OPCIJE = (
    {"value": "TR", "label": "TR — trupci"},
    {"value": "PR", "label": "PR — prostorno drvo"},
)
STATUS_OPCIJE = (
    {"value": "otvorena", "label": "otvorena"},
    {"value": "zatvorena", "label": "zatvorena"},
)
PLACENO_OPCIJE = (
    {"value": "DA", "label": "DA"},
    {"value": "NE", "label": "NE"},
    {"value": "GARANCIJA", "label": "GARANCIJA"},
)
JN_ROK_DANA = 15

KOMERCIJALNI_ZAPISI = {"ugovori", "dispozicije", "blokade"}
SVE_OTPREME = {"admin", "komercijala", "voditelj"}
JN_KOMERCIJALNI_ZAPISI = {"jn", "javno_nadmetanje"}
JN_SUMARIJSKI_ZAPISI = {"jn_popratnice"}
OTPREMNI_ZAPISI = {"otpreme", "jn_popratnice"}

IZVORI = {
    "kupac": ("kupac", "1 = 1", "naziv, oib"),
    "sumarija": ("sumarija", "aktivan = 1", "kod, naziv"),
    "vrsta": ("vrsta", "aktivan = 1", "kod, naziv"),
    "klasa": ("klasa", "aktivan = 1", "kod, naziv"),
    "korisnik": ("korisnik", "aktivan = 1", "ime"),
    "jn": ("jn", "1 = 1", "broj, datum_otvaranja"),
}

IZJAVE_SUM = "COALESCE((SELECT SUM(i.iznos) FROM izjava i WHERE i.ugovor_id = u.id), 0)"
KOLICINA_D = "COALESCE(d.kolicina_eff, d.kolicina)"
PREOSTALO_D = f"""({KOLICINA_D} - COALESCE((
    SELECT SUM(o.kolicina) FROM otprema o
    WHERE o.dispozicija_id = d.id AND o.ponistena = 0
), 0))"""
ODABIR_D = f"""
    SELECT d.id, d.broj, d.godina, d.kolicina, d.kolicina_eff,
           d.datum_izdavanja, d.status, d.javna_nabava,
           d.povratak_ugovoru, d.zatvorena_napomena,
           d.napomena, s.naziv AS sumarija, k.naziv AS kupac,
           k.blokiran AS kupac_blokiran,
           v.kod AS vrsta, kl.kod AS klasa, d.tip,
           {PREOSTALO_D} AS preostalo
    FROM dispozicija d
    JOIN sumarija s ON s.id = d.sumarija_id
    JOIN kupac k ON k.id = d.kupac_id
    JOIN vrsta v ON v.id = d.vrsta_id
    JOIN klasa kl ON kl.id = d.klasa_id
"""
BROJ_D = """
    SELECT COUNT(*) FROM dispozicija d
    JOIN sumarija s ON s.id = d.sumarija_id
    JOIN kupac k ON k.id = d.kupac_id
    JOIN vrsta v ON v.id = d.vrsta_id
    JOIN klasa kl ON kl.id = d.klasa_id
"""
ODABIR_O = """
    SELECT o.id, o.broj_popratnice, o.datum, o.kolicina, o.ponistena,
           o.ponistena_razlog, d.broj AS dispozicija, k.naziv AS kupac,
           s.naziv AS sumarija, v.kod AS vrsta, kl.kod AS klasa, d.tip
    FROM otprema o
    JOIN dispozicija d ON d.id = o.dispozicija_id
    JOIN sumarija s ON s.id = d.sumarija_id
    JOIN kupac k ON k.id = d.kupac_id
    JOIN vrsta v ON v.id = d.vrsta_id
    JOIN klasa kl ON kl.id = d.klasa_id
"""
BROJ_O = """
    SELECT COUNT(*) FROM otprema o
    JOIN dispozicija d ON d.id = o.dispozicija_id
    JOIN sumarija s ON s.id = d.sumarija_id
    JOIN kupac k ON k.id = d.kupac_id
    JOIN vrsta v ON v.id = d.vrsta_id
    JOIN klasa kl ON kl.id = d.klasa_id
"""

SORT_OPCIJE = {
    "ugovori": {
        "id": "u.id",
        "godina": "u.godina",
        "kupac": "k.naziv",
        "vrsta": "v.kod",
        "klasa": "kl.kod",
        "ugovoreno": "u.kolicina_ugovorena",
        "ugovor_plus_izjave": f"u.kolicina_ugovorena + {IZJAVE_SUM}",
        "napisano_dispozicija": f"""COALESCE((
            SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
        ), 0)""",
        "izdano": f"""COALESCE((
            SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
        ), 0)""",
        "za_napisati_disp": f"u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE(("
        f"SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id), 0)",
        "preostalo": f"u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE(("
        f"SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id), 0)",
        "za_otpremiti": f"u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE(("
        "SELECT SUM(o.kolicina) FROM otprema o JOIN dispozicija d2 ON d2.id = o.dispozicija_id WHERE d2.kupac_id = u.kupac_id AND d2.javna_nabava = 0 AND o.ponistena = 0), 0)",
        "preostalo_postotak": "preostalo_postotak",
    },
    "dispozicije": {
        "broj": "d.broj",
        "datum": "d.datum_izdavanja",
        "sumarija": "s.naziv",
        "kupac": "k.naziv",
        "vrsta": "v.kod || '-' || kl.kod || '-' || d.tip",
        "kolicina": "d.kolicina",
        "preostalo": PREOSTALO_D,
        "status": "d.status",
    },
    "otpreme": {
        "broj": "o.broj_popratnice",
        "datum": "o.datum",
        "dispozicija": "d.broj",
        "sumarija": "s.naziv",
        "kupac": "k.naziv",
        "vrsta": "v.kod || '-' || kl.kod || '-' || d.tip",
        "kolicina": "o.kolicina",
        "ponistena": "o.ponistena",
    },
    "blokade": {
        "kupac": "k.naziv",
        "oib": "k.oib",
        "razlog": "k.blokada_razlog",
        "od": "k.blokada_od",
        "do": "k.blokada_do",
    },
    "dokumenti": {
        "kupac": "k.naziv",
        "oib": "COALESCE(k.oib, '')",
        "ugovori": "(SELECT COUNT(*) FROM ugovor u WHERE u.kupac_id = k.id)",
        "pdf": "(SELECT COUNT(*) FROM dokument d JOIN ugovor u2 ON u2.id = d.ugovor_id WHERE u2.kupac_id = k.id)",
    },
    "jn": {
        "kupac": "k.naziv",
        "broj": "j.broj",
        "datum": "j.datum_otvaranja",
        "placeno": "j.placeno",
        "sumarija": "s.naziv",
        "broj_disp": "GROUP_CONCAT(DISTINCT d.broj)",
        "kolicina": "COALESCE(SUM(d.kolicina), 0)",
        "otprema": "COALESCE(SUM(otp.otpremljeno), 0)",
        "preostalo": "COALESCE(SUM(d.kolicina), 0) - COALESCE(SUM(otp.otpremljeno), 0)",
    },
    "javno_nadmetanje": {
        "jn": "j.broj",
        "broj": "d.broj",
        "kupac": "k.naziv",
        "sumarija": "s.naziv",
        "vrsta": "v.kod || '-' || kl.kod || '-' || d.tip",
        "kolicina": "d.kolicina",
        "otpremljeno": """COALESCE((
            SELECT SUM(o.kolicina) FROM otprema o
            WHERE o.dispozicija_id = d.id AND o.ponistena = 0
        ), 0)""",
        "preostalo": PREOSTALO_D,
        "status": "d.status",
    },
}

SORT_SUMARIJA = {
    "dispozicije": {"broj", "kupac", "vrsta", "kolicina", "preostalo"},
    "otpreme": {"broj", "kupac", "vrsta", "kolicina"},
    "javno_nadmetanje": {
        "jn",
        "broj",
        "kupac",
        "vrsta",
        "kolicina",
        "otpremljeno",
        "preostalo",
        "status",
    },
}
SORT_ZADANO = {
    "ugovori": "u.godina DESC, k.naziv, v.kod, kl.kod",
    "dispozicije": "d.datum_izdavanja DESC, d.broj",
    "otpreme": "o.datum DESC, o.broj_popratnice",
    "blokade": "k.naziv",
    "dokumenti": "k.naziv, k.id",
    "jn": "j.datum_otvaranja DESC, j.id DESC",
    "javno_nadmetanje": "j.datum_otvaranja DESC, d.id DESC",
}
SORT_TIE = {
    "ugovori": "u.id DESC",
    "dispozicije": "d.id DESC",
    "otpreme": "o.id DESC",
    "blokade": "k.id DESC",
    "dokumenti": "k.id DESC",
    "jn": "j.id DESC",
    "javno_nadmetanje": "d.id DESC",
}
SORT_OPCIJE["jn_popratnice"] = SORT_OPCIJE["otpreme"]
SORT_SUMARIJA["jn_popratnice"] = SORT_SUMARIJA["otpreme"]
SORT_ZADANO["jn_popratnice"] = SORT_ZADANO["otpreme"]
SORT_TIE["jn_popratnice"] = SORT_TIE["otpreme"]


class GreskaForme(ValueError):
    def __init__(self, poruka: str, polje: str | None = None):
        super().__init__(poruka)
        self.polje = polje


def _parametar(request: Request, ime: str) -> str:
    return request.query_params.get(ime, "").strip()


def _cijeli_parametar(request: Request, ime: str) -> int | None:
    try:
        return int(_parametar(request, ime))
    except ValueError:
        return None


def _uvjet_like(tekst: str, stupci: list[str]) -> tuple[str, list[str]]:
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


def polje(
    ime: str,
    natpis: str,
    tip: str = "text",
    obavezan: bool = True,
    izvornik: str | None = None,
    fiksne: tuple[dict[str, str], ...] | None = None,
    zadano: Any = None,
    cijeli: bool = False,
) -> dict[str, Any]:
    return {
        "ime": ime,
        "natpis": natpis,
        "tip": tip,
        "obavezan": obavezan,
        "izvornik": izvornik,
        "fiksne": fiksne,
        "zadano": zadano,
        "cijeli": cijeli,
    }


def _polja_otpreme(izvornik: str = "dispozicija") -> list[dict[str, Any]]:
    return [
        polje("broj_popratnice", "Broj popratnice"),
        polje("dispozicija_id", "JN dispozicija" if izvornik == "jn_dispozicija" else "Dispozicija", "dispozicija", izvornik=izvornik),
        polje("datum", "Datum otpreme", "date", zadano=date.today().isoformat()),
        polje("kolicina", "Količina (m³)", "number"),
        polje("napomena", "Napomena", obavezan=False),
        polje("ponistena", "Poništena", "checkbox", False, zadano=0),
        polje("ponistena_razlog", "Razlog poništenja", obavezan=False),
    ]


KONFIG: dict[str, dict[str, Any]] = {
    "ugovori": {
        "naziv": "Ugovori",
        "tablica": "ugovor",
        "polja": [
            polje("godina", "Godina", "number", cijeli=True, zadano=date.today().year),
            polje("kupac_id", "Kupac", "select", izvornik="kupac"),
            polje("vrsta_id", "Vrsta drveta", "select", izvornik="vrsta"),
            polje("klasa_id", "Klasa drveta", "select", izvornik="klasa"),
            polje("tip", "Tip", "select", fiksne=TIP_OPCIJE, zadano="TR"),
            polje("kolicina_ugovorena", "Ugovorena količina (m³)", "number"),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
    "dispozicije": {
        "naziv": "Dispozicije",
        "tablica": "dispozicija",
        "polja": [
            polje("broj", "Broj dispozicije"),
            polje("godina", "Godina", "number", cijeli=True, zadano=date.today().year),
            polje("sumarija_id", "Šumarija", "select", izvornik="sumarija"),
            polje("kupac_id", "Kupac", "select", izvornik="kupac"),
            polje("ugovor_id", "Ugovor", "select", False, izvornik="ugovor"),
            polje("vrsta_id", "Vrsta drveta", "select", izvornik="vrsta"),
            polje("klasa_id", "Klasa drveta", "select", izvornik="klasa"),
            polje("tip", "Tip", "select", fiksne=TIP_OPCIJE, zadano="TR"),
            polje("kolicina", "Količina (m³)", "number"),
            polje("datum_izdavanja", "Datum izdavanja", "date", zadano=date.today().isoformat()),
            polje("status", "Status", "select", fiksne=STATUS_OPCIJE, zadano="otvorena"),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
    "otpreme": {
        "naziv": "Otpreme",
        "tablica": "otprema",
        "polja": _polja_otpreme(),
    },
    "jn_popratnice": {
        "naziv": "JN_popratnice",
        "tablica": "otprema",
        "polja": _polja_otpreme("jn_dispozicija"),
    },
    "blokade": {
        "naziv": "Blokade kupaca",
        "tablica": "stop_potvrda",
        "polja": [
            polje("kupac_id", "Kupac", "select", izvornik="kupac"),
            polje("korisnik_id", "Korisnik koji potvrđuje STOP", "select", izvornik="korisnik"),
            polje("datum", "Datum potvrde", "date", zadano=date.today().isoformat()),
            polje("blokada_razlog", "Razlog blokade (opcionalno)", obavezan=False),
            polje("blokada_od", "Blokada od", "date"),
            polje("blokada_do", "Blokada do (opcionalno)", "date", obavezan=False),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
    "jn": {
        "naziv": "JN_STANJE",
        "tablica": "jn",
        "polja": [
            polje("broj", "Broj JN"),
            polje("kupac_id", "Kupac — odaberi ili upiši novi", "kupac", izvornik="kupac"),
            polje("sumarija_id", "Šumarija", "select", izvornik="sumarija"),
            polje("datum_otvaranja", "Datum otvaranja JN", "date", zadano=date.today().isoformat()),
            polje("placeno", "Plaćeno", "select", fiksne=PLACENO_OPCIJE, zadano="DA"),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
    "javno_nadmetanje": {
        "naziv": "JN_dispozicije",
        "tablica": "dispozicija",
        "polja": [
            polje("jn_id", "Javno nadmetanje", "select", izvornik="jn"),
            polje("broj", "Broj dispozicije"),
            polje("godina", "Godina", "number", cijeli=True, zadano=date.today().year),
            polje("sumarija_id", "Šumarija", "select", izvornik="sumarija"),
            polje("kupac_id", "Kupac — odaberi ili upiši novi", "kupac", izvornik="kupac"),
            polje("vrsta_id", "Vrsta drveta", "select", izvornik="vrsta"),
            polje("klasa_id", "Klasa drveta", "select", izvornik="klasa"),
            polje("tip", "Tip", "select", fiksne=TIP_OPCIJE, zadano="TR"),
            polje("kolicina", "Količina (m³)", "number"),
            polje("datum_izdavanja", "Datum izdavanja", "date", zadano=date.today().isoformat()),
            polje("status", "Status", "select", fiksne=STATUS_OPCIJE, zadano="otvorena"),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
}


def _provjeri_pokretanje(request: Request) -> None:
    greska = getattr(request.app.state, "db_greska", None)
    if greska is None:
        return
    status = greska[0]
    if status == 503:
        raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.")
    raise HTTPException(500, "Baza nije ispravno inicijalizirana.")


def _trazena_prijava(request: Request):
    korisnik = auth.trenutni_korisnik(request)
    if korisnik is None:
        return None, RedirectResponse("/prijava", status_code=303)
    return korisnik, None


def _smije_pisati(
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


def _uploads_root() -> Path:
    putanja = os.environ.get("DISPOZICIJE_UPLOADS")
    return Path(putanja) if putanja else db.ROOT / "instance" / "uploads"


def _sigurno_ime_dokumenta(naziv: str) -> str:
    osnovno = Path(naziv or "dokument.pdf").name
    osnovno = unicodedata.normalize("NFKD", osnovno)
    osnovno = "".join(znak for znak in osnovno if not unicodedata.combining(znak))
    osnovno = re.sub(r"[^A-Za-z0-9._-]+", "_", osnovno).strip("._")
    if not osnovno or not osnovno.lower().endswith(".pdf"):
        osnovno = (osnovno or "dokument") + ".pdf"
    return osnovno[:120]


def _putanja_dokumenta(relativna_putanja: str) -> Path:
    korijen = _uploads_root().resolve()
    cilj = (korijen / relativna_putanja).resolve()
    if korijen != cilj and korijen not in cilj.parents:
        raise HTTPException(404, "Dokument ne postoji.")
    return cilj


def _zabrana_dokumenata(request: Request, korisnik: dict[str, Any]):
    smije, poruka = _smije_pisati(korisnik, "ugovori")
    if not smije:
        return _render(request, greska=poruka, status_code=403)
    return None


def _tekst(forma: Any, ime: str, natpis: str, obavezan: bool = True) -> str | None:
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


def _broj(
    forma: Any, ime: str, natpis: str, obavezan: bool = True, cijeli: bool = False
) -> int | float | None:
    tekst = _tekst(forma, ime, natpis, obavezan)
    if tekst is None:
        return None
    try:
        vrijednost = float(tekst.replace(",", "."))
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


def _iznos(forma: Any, ime: str, natpis: str) -> float:
    tekst = _tekst(forma, ime, natpis)
    if tekst is None:
        raise ValueError(f"{natpis} je obavezno polje.")
    try:
        vrijednost = float(tekst.replace(",", "."))
    except ValueError as exc:
        raise ValueError(f"{natpis} mora biti broj.") from exc
    if not math.isfinite(vrijednost) or vrijednost == 0:
        raise ValueError(f"{natpis} mora biti različit od nule.")
    return round(vrijednost, 2)


def _datum(forma: Any, ime: str, natpis: str, obavezan: bool = True) -> str | None:
    tekst = _tekst(forma, ime, natpis, obavezan)
    if tekst is None:
        return None
    if not DATUM_OBRAZAC.fullmatch(tekst):
        raise ValueError(f"{natpis} mora biti datum u obliku GGGG-MM-DD.")
    try:
        date.fromisoformat(tekst)
    except ValueError as exc:
        raise ValueError(f"{natpis} nije stvarni datum.") from exc
    return tekst


def _checkbox(forma: Any, ime: str) -> int:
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


def _etiketa(red: dict[str, Any]) -> str:
    kod = red.get("kod")
    naziv = red.get("naziv")
    if kod and naziv:
        return f"{kod} — {naziv}"
    if naziv:
        oib = red.get("oib")
        return f"{naziv} ({oib})" if oib else str(naziv)
    if red.get("ime"):
        return str(red["ime"])
    return str(kod or red.get("broj") or red.get("id", ""))


def _opcije(
    conn: sqlite3.Connection,
    polje_def: dict[str, Any],
    trenutno: Any,
    sumarija_id: int | None = None,
) -> list[dict[str, Any]]:
    if polje_def["fiksne"] is not None:
        return [
            {
                "value": opcija["value"],
                "label": opcija["label"],
                "selected": str(trenutno) == opcija["value"],
            }
            for opcija in polje_def["fiksne"]
        ]

    izvornik = polje_def["izvornik"]
    trenutni_id = trenutno if isinstance(trenutno, int) else -1

    if izvornik == "sumarija" and sumarija_id is not None:
        redovi = conn.execute(
            """
            SELECT id, kod, naziv FROM sumarija
            WHERE aktivan = 1 AND id = ?
            ORDER BY kod
            """,
            (sumarija_id,),
        ).fetchall()
        return [
            {
                "value": str(red["id"]),
                "label": _etiketa(dict(red)),
                "selected": trenutno is not None and red["id"] == trenutno,
            }
            for red in redovi
        ]

    if izvornik == "jn":
        uvjet = "AND j.sumarija_id = ?" if sumarija_id is not None else ""
        parametri: list[Any] = [trenutni_id]
        if sumarija_id is not None:
            parametri.append(sumarija_id)
        redovi = conn.execute(
            f"""
            SELECT j.id, j.broj, j.datum_otvaranja, j.placeno,
                   k.naziv AS kupac, k.oib AS kupac_oib, k.id AS kupac_id,
                   s.naziv AS sumarija, s.id AS sumarija_id
            FROM jn j
            JOIN kupac k ON k.id = j.kupac_id
            JOIN sumarija s ON s.id = j.sumarija_id
            WHERE (1 = 1 OR j.id = ?) {uvjet}
            ORDER BY j.datum_otvaranja DESC, j.broj
            """,
            parametri,
        ).fetchall()
        return [
            {
                "value": str(red["id"]),
                "label": (
                    f"{red['broj']} / {red['kupac']} / {red['sumarija']} "
                    f"({red['datum_otvaranja']}, {red['placeno']})"
                ),
                "kupac_id": red["kupac_id"],
                "kupac_naziv": _etiketa(
                    {"naziv": red["kupac"], "oib": red["kupac_oib"]}
                ),
                "sumarija_id": red["sumarija_id"],
                "placeno": red["placeno"],
                "datum_otvaranja": red["datum_otvaranja"],
                "prekoraceno": _jn_rok_prekoracen(red),
                "selected": trenutno is not None and red["id"] == trenutno,
            }
            for red in redovi
        ]

    if izvornik == "ugovor":
        redovi = conn.execute(
            f"""
            SELECT u.id, u.kupac_id, u.godina, u.vrsta_id, u.klasa_id, u.tip,
                   k.naziv AS kupac, v.kod AS vrsta, kl.kod AS klasa,
                   u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE((
                       SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
                   ), 0) AS preostalo
            FROM ugovor u
            JOIN kupac k ON k.id = u.kupac_id
            JOIN vrsta v ON v.id = u.vrsta_id
            JOIN klasa kl ON kl.id = u.klasa_id
            WHERE u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE((
                      SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
                  ), 0) > 0 OR u.id = ?
            ORDER BY u.godina DESC, k.naziv, v.kod, kl.kod
            """,
            (trenutni_id,),
        ).fetchall()
        return [
            {
                "value": str(red["id"]),
                "label": (
                    f"{red['godina']} / {red['kupac']} / {red['vrsta']}-{red['klasa']}-{red['tip']} "
                    f"({red['preostalo']:.2f} m³)"
                ),
                "kupac_id": red["kupac_id"],
                "godina": red["godina"],
                "vrsta_id": red["vrsta_id"],
                "klasa_id": red["klasa_id"],
                "tip": red["tip"],
                "selected": trenutno is not None and red["id"] == trenutno,
            }
            for red in redovi
        ]

    if izvornik == "dispozicija":
        uvjeti_d = [
            "d.javna_nabava = 0",
            "d.ugovor_id IS NOT NULL",
            """((d.status = 'otvorena' AND
                   COALESCE(d.kolicina_eff, d.kolicina) - COALESCE((
                       SELECT SUM(o.kolicina) FROM otprema o
                       WHERE o.dispozicija_id = d.id AND o.ponistena = 0
                   ), 0) > 0) OR d.id = ?)""",
        ]
        parametri: list[Any] = [trenutni_id]
        if sumarija_id is not None:
            uvjeti_d.append("d.sumarija_id = ?")
            parametri.append(sumarija_id)
        redovi = conn.execute(
            f"""
            SELECT d.id, d.broj, d.kolicina, k.naziv AS kupac, u.id AS ugovor_id,
                   COALESCE(d.kolicina_eff, d.kolicina) - COALESCE((
                       SELECT SUM(o.kolicina) FROM otprema o
                       WHERE o.dispozicija_id = d.id AND o.ponistena = 0
                   ), 0) AS preostalo
            FROM dispozicija d
            JOIN kupac k ON k.id = d.kupac_id
            JOIN ugovor u ON u.id = d.ugovor_id
            WHERE {' AND '.join(uvjeti_d)}
            ORDER BY d.datum_izdavanja DESC, d.broj
            """,
            parametri,
        ).fetchall()
        return [
            {
                "value": str(red["id"]),
                "label": f"{red['broj']} / {red['kupac']} / UG {red['ugovor_id']} ({red['preostalo']:.2f} m3)",
                "selected": trenutno is not None and red["id"] == trenutno,
            }
            for red in redovi
        ]

    if izvornik == "jn_dispozicija":
        uvjeti = [
            "d.javna_nabava = 1",
            "d.jn_id IS NOT NULL",
            """(d.status = 'otvorena' AND
                COALESCE(d.kolicina_eff, d.kolicina) - COALESCE((
                    SELECT SUM(o.kolicina) FROM otprema o
                    WHERE o.dispozicija_id = d.id AND o.ponistena = 0
                ), 0) > 0 OR d.id = ?)""",
        ]
        parametri = [trenutni_id]
        if sumarija_id is not None:
            uvjeti.append("d.sumarija_id = ?")
            parametri.append(sumarija_id)
        redovi = conn.execute(
            f"""
            SELECT d.id, d.broj, d.kolicina, j.broj AS jn_broj, k.naziv AS kupac,
                   COALESCE(d.kolicina_eff, d.kolicina) - COALESCE((
                       SELECT SUM(o.kolicina) FROM otprema o
                       WHERE o.dispozicija_id = d.id AND o.ponistena = 0
                   ), 0) AS preostalo
            FROM dispozicija d
            JOIN jn j ON j.id = d.jn_id
            JOIN kupac k ON k.id = d.kupac_id
            WHERE {' AND '.join(uvjeti)}
            ORDER BY j.datum_otvaranja DESC, d.broj
            """,
            parametri,
        ).fetchall()
        return [
            {
                "value": str(red["id"]),
                "label": (
                    f"{red['jn_broj']} / {red['broj']} / {red['kupac']} "
                    f"({red['preostalo']:.2f} m³)"
                ),
                "selected": trenutno is not None and red["id"] == trenutno,
            }
            for red in redovi
        ]

    tablica, uvjet, redoslijed = IZVORI[izvornik]
    redovi = conn.execute(
        f"SELECT * FROM {tablica} WHERE ({uvjet}) OR id = ? ORDER BY {redoslijed}",
        (trenutni_id,),
    ).fetchall()
    opcije: list[dict[str, Any]] = []
    for red in redovi:
        opcija = {
            "value": str(red["id"]),
            "label": _etiketa(dict(red)),
            "selected": trenutno is not None and red["id"] == trenutno,
        }
        if izvornik == "kupac":
            opcija["blokiran"] = bool(red["blokiran"])
        opcije.append(opcija)
    return opcije


def _dopustena_opcija(
    conn: sqlite3.Connection,
    polje_def: dict[str, Any],
    vrijednost: Any,
    trenutno: Any,
    sumarija_id: int | None = None,
) -> bool:
    if polje_def["fiksne"] is not None:
        return str(vrijednost) in {opcija["value"] for opcija in polje_def["fiksne"]}
    izvornik = polje_def["izvornik"]
    trenutni_id = trenutno if isinstance(trenutno, int) else -1
    if izvornik == "jn":
        red = conn.execute(
            "SELECT id FROM jn WHERE id = ? OR id = ?",
            (vrijednost, trenutni_id),
        ).fetchone()
        return red is not None
    if izvornik == "ugovor":
        red = conn.execute(
            f"""
            SELECT u.id FROM ugovor u
            WHERE u.id = ? AND (u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE((
                SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
            ), 0) > 0 OR u.id = ?)
            """,
            (vrijednost, trenutni_id),
        ).fetchone()
        return red is not None
    if izvornik == "dispozicija":
        red = conn.execute(
            """
            SELECT d.id FROM dispozicija d
            WHERE d.id = ? AND (d.status = 'otvorena' OR d.id = ?)
            """,
            (vrijednost, trenutni_id),
        ).fetchone()
        return red is not None
    if izvornik == "jn_dispozicija":
        uvjeti = [
            "d.id = ?",
            "d.javna_nabava = 1",
            "d.jn_id IS NOT NULL",
            "(d.status = 'otvorena' OR d.id = ?)",
        ]
        parametri = [vrijednost, trenutni_id]
        if sumarija_id is not None:
            uvjeti.append("d.sumarija_id = ?")
            parametri.append(sumarija_id)
        red = conn.execute(
            f"SELECT d.id FROM dispozicija d WHERE {' AND '.join(uvjeti)}",
            parametri,
        ).fetchone()
        return red is not None
    tablica, uvjet, _ = IZVORI[izvornik]
    red = conn.execute(
        f"SELECT id FROM {tablica} WHERE id = ? AND (({uvjet}) OR id = ?)",
        (vrijednost, trenutni_id),
    ).fetchone()
    return red is not None


def _kupac_id_iz_unosa(
    conn: sqlite3.Connection, unos: str, korisnik_id: int | None = None
) -> int:
    tekst = unos.strip()
    if not tekst:
        raise ValueError("Kupac je obavezan.")
    kandidati = [tekst]
    oib_match = re.search(r"\(([^()]*)\)\s*$", tekst)
    if oib_match:
        kandidati.append(tekst[: oib_match.start()].strip())
        red_po_oib = conn.execute(
            """
            SELECT id FROM kupac
            WHERE norm_tekst(oib) = norm_tekst(?)
            ORDER BY id LIMIT 1
            """,
            (oib_match.group(1).strip(),),
        ).fetchone()
        if red_po_oib is not None:
            return int(red_po_oib["id"])
    if tekst.isdigit():
        red_po_id = conn.execute(
            "SELECT id FROM kupac WHERE id = ?", (int(tekst),)
        ).fetchone()
        if red_po_id is not None:
            return int(red_po_id["id"])
    for kandidat in kandidati:
        red = conn.execute(
            """
            SELECT id FROM kupac
            WHERE norm_tekst(naziv) = norm_tekst(?)
            ORDER BY id LIMIT 1
            """,
            (kandidat,),
        ).fetchone()
        if red is not None:
            return int(red["id"])
    cur = conn.execute(
        """
        INSERT INTO kupac (naziv, oib, napomena, blokiran)
        VALUES (?, NULL, 'Kreirano pri upisu javnog nadmetanja.', 0)
        """,
        (tekst,),
    )
    novi_id = int(cur.lastrowid)
    _audit(
        conn,
        "kupac",
        novi_id,
        "kreiranje",
        "Novi kupac s javnog nadmetanja.",
        korisnik_id,
    )
    return novi_id


def _parse_form(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    forma: Any,
    trenutni: dict[str, Any] | None = None,
    korisnik_id: int | None = None,
    sumarija_id: int | None = None,
) -> dict[str, Any]:
    trenutni = trenutni or {}
    vrijednosti: dict[str, Any] = {}

    for polje_def in config["polja"]:
        ime = polje_def["ime"]
        natpis = polje_def["natpis"]
        tip = polje_def["tip"]

        if tip == "checkbox":
            vrijednosti[ime] = _checkbox(forma, ime)
            continue

        sirovo = forma.get(ime)
        if sirovo is None:
            if polje_def["obavezan"]:
                raise ValueError(f"{natpis} je obavezno polje.")
            vrijednosti[ime] = None
            continue
        if not isinstance(sirovo, str):
            raise ValueError(f"{natpis} mora biti tekstno polje.")
        tekst = sirovo.strip()
        if not tekst:
            if polje_def["obavezan"]:
                raise ValueError(f"{natpis} je obavezno polje.")
            vrijednosti[ime] = None
            continue

        if tip == "kupac":
            vrijednosti[ime] = _kupac_id_iz_unosa(conn, tekst, korisnik_id)
            continue

        if tip in {"select", "dispozicija"}:
            if polje_def.get("fiksne") is None:
                try:
                    odabrano: Any = int(tekst)
                except ValueError as exc:
                    raise ValueError(f"Odabrani {natpis.lower()} nije ispravan.") from exc
                if not _dopustena_opcija(
                    conn, polje_def, odabrano, trenutni.get(ime), sumarija_id
                ):
                    if polje_def.get("izvornik") == "jn_dispozicija":
                        raise ValueError("Odabrana JN dispozicija nije dostupna.")
                    raise ValueError(f"Odabrani {natpis.lower()} nije dostupan.")
                vrijednosti[ime] = odabrano
            else:
                if not _dopustena_opcija(
                    conn, polje_def, tekst, trenutni.get(ime), sumarija_id
                ):
                    raise ValueError(f"Odabrani {natpis.lower()} nije dostupan.")
                vrijednosti[ime] = tekst
            continue

        if tip == "date":
            vrijednosti[ime] = _datum(forma, ime, natpis)
            continue

        if tip == "number":
            vrijednosti[ime] = _broj(forma, ime, natpis, True, polje_def["cijeli"])
            continue

        vrijednosti[ime] = tekst

    return vrijednosti


def _postoji_vrsta_klasa(
    conn: sqlite3.Connection, vrsta_id: int, klasa_id: int, tip: str
) -> bool:
    red = conn.execute(
        """
        SELECT id FROM vrsta_klasa
        WHERE vrsta_id = ? AND klasa_id = ? AND tip = ? AND aktivan = 1
        """,
        (vrsta_id, klasa_id, tip),
    ).fetchone()
    return red is not None


def _preostalo_ugovora(
    conn: sqlite3.Connection, ugovor_id: int, bez_dispozicije: int | None = None
) -> float:
    ugovor = conn.execute(
        "SELECT kolicina_ugovorena FROM ugovor WHERE id = ?", (ugovor_id,)
    ).fetchone()
    if ugovor is None:
        raise ValueError("Ugovor ne postoji.")
    izjave = conn.execute(
        "SELECT COALESCE(SUM(iznos), 0) AS iznos FROM izjava WHERE ugovor_id = ?",
        (ugovor_id,),
    ).fetchone()["iznos"]
    izdano = conn.execute(
        """
        SELECT COALESCE(SUM(COALESCE(kolicina_eff, kolicina)), 0) AS izdano
        FROM dispozicija
        WHERE ugovor_id = ? AND (? IS NULL OR id != ?)
        """,
        (ugovor_id, bez_dispozicije, bez_dispozicije),
    ).fetchone()["izdano"]
    return float(ugovor["kolicina_ugovorena"]) + float(izjave) - float(izdano)


def _preostalo_dispozicije(
    conn: sqlite3.Connection, dispozicija_id: int, bez_otpreme: int | None = None
) -> float:
    dispozicija = conn.execute(
        "SELECT COALESCE(kolicina_eff, kolicina) AS kolicina "
        "FROM dispozicija WHERE id = ?",
        (dispozicija_id,),
    ).fetchone()
    if dispozicija is None:
        raise ValueError("Dispozicija ne postoji.")
    otpremljeno = conn.execute(
        """
        SELECT COALESCE(SUM(kolicina), 0) AS otpremljeno FROM otprema
        WHERE dispozicija_id = ? AND ponistena = 0 AND (? IS NULL OR id != ?)
        """,
        (dispozicija_id, bez_otpreme, bez_otpreme),
    ).fetchone()["otpremljeno"]
    return float(dispozicija["kolicina"]) - float(otpremljeno)


def _kupac_blokiran(conn: sqlite3.Connection, kupac_id: int) -> bool:
    red = conn.execute("SELECT blokiran FROM kupac WHERE id = ?", (kupac_id,)).fetchone()
    return red is not None and red["blokiran"] == 1


def _jn_rok_prekoracen(red: dict[str, Any] | sqlite3.Row) -> bool:
    if str(red["placeno"]).upper() != "NE":
        return False
    try:
        otvaranje = date.fromisoformat(str(red["datum_otvaranja"]))
    except (TypeError, ValueError):
        return False
    return (date.today() - otvaranje).days > JN_ROK_DANA


def _provjeri_jedinstveno(
    conn: sqlite3.Connection, tablica: str, stupac: str, vrijednost: str, zapis_id: int | None
) -> None:
    red = conn.execute(
        f"""
        SELECT id FROM {tablica}
        WHERE upper(trim({stupac})) = upper(trim(?)) AND (? IS NULL OR id != ?)
        """,
        (vrijednost, zapis_id, zapis_id),
    ).fetchone()
    if red is not None:
        raise ValueError("Zapis s tim brojem već postoji.")


def _opis_neuskladenosti_ugovora(
    conn: sqlite3.Connection, ugovor_id: int, vrijednosti: dict[str, Any]
) -> str:
    ugovor = conn.execute(
        """
        SELECT godina, vrsta_id, klasa_id, tip FROM ugovor WHERE id = ?
        """,
        (ugovor_id,),
    ).fetchone()
    if ugovor is None:
        return "odabrani ugovor ne postoji"
    polja = (
        ("godina", "godina"),
        ("vrsta", "vrsta_id"),
        ("klasa", "klasa_id"),
        ("tip", "tip"),
    )
    neuskladeno = [
        f"{natpis} (ugovor: {ugovor[ime]}, dispozicija: {vrijednosti[ime]})"
        for natpis, ime in polja
        if ugovor[ime] != vrijednosti[ime]
    ]
    return ", ".join(neuskladeno)


def _validiraj(
    conn: sqlite3.Connection,
    kljuc: str,
    vrijednosti: dict[str, Any],
    zapis_id: int | None,
    korisnik: dict[str, Any] | None = None,
    potvrda_ugovora: bool = False,
) -> str | None:
    if kljuc == "ugovori":
        if not _dopustena_opcija(
            conn, KONFIG["ugovori"]["polja"][1], vrijednosti["kupac_id"], None
        ):
            raise ValueError("Odabrani kupac nije dostupan.")
        if not _postoji_vrsta_klasa(
            conn, vrijednosti["vrsta_id"], vrijednosti["klasa_id"], vrijednosti["tip"]
        ):
            raise ValueError("Kombinacija vrste, klase i tipa ne postoji ili nije aktivna.")
        if zapis_id is not None:
            izdano = conn.execute(
                "SELECT COALESCE(SUM(COALESCE(kolicina_eff, kolicina)), 0) AS izdano "
                "FROM dispozicija WHERE ugovor_id = ?",
                (zapis_id,),
            ).fetchone()["izdano"]
            izjave = conn.execute(
                "SELECT COALESCE(SUM(iznos), 0) AS iznos FROM izjava WHERE ugovor_id = ?",
                (zapis_id,),
            ).fetchone()["iznos"]
            if (
                float(vrijednosti["kolicina_ugovorena"]) + float(izjave) + 1e-9
                < float(izdano)
            ):
                raise ValueError(
                    "Ugovor s izjavama ne može biti manji od već izdanih dispozicija."
                )
            prva_dispozicija = conn.execute(
                """
                SELECT godina, kupac_id, vrsta_id, klasa_id, tip FROM dispozicija
                WHERE ugovor_id = ? ORDER BY id LIMIT 1
                """,
                (zapis_id,),
            ).fetchone()
            if prva_dispozicija is not None:
                ista_kljucna_polja = all(
                    prva_dispozicija[ime] == vrijednosti[ime]
                    for ime in ("godina", "kupac_id", "vrsta_id", "klasa_id", "tip")
                )
                if not ista_kljucna_polja:
                    raise ValueError(
                        "Ključna polja ugovora ne smiju se mijenjati dok ima izdanih dispozicija."
                    )
        return

    if kljuc == "dispozicije":
        _provjeri_jedinstveno(
            conn, "dispozicija", "broj", vrijednosti["broj"], zapis_id
        )
        if not _dopustena_opcija(
            conn, KONFIG["dispozicije"]["polja"][2], vrijednosti["sumarija_id"], None
        ):
            raise ValueError("Odabrana šumarija nije dostupna.")
        if _kupac_blokiran(conn, vrijednosti["kupac_id"]):
            raise ValueError("Kupac je blokiran i ne može dobiti novu dispoziciju.")
        upozorenja: list[str] = []
        if not _postoji_vrsta_klasa(
            conn, vrijednosti["vrsta_id"], vrijednosti["klasa_id"], vrijednosti["tip"]
        ):
            upozorenja.append(
                "Upozorenje: kombinacija vrste, klase i tipa nije u šifrarniku; "
                "dispozicija je ipak spremljena."
            )
        stara = None
        if zapis_id is not None:
            stara = conn.execute(
                "SELECT javna_nabava, status, kolicina_eff FROM dispozicija WHERE id = ?",
                (zapis_id,),
            ).fetchone()
            if stara is not None and stara["javna_nabava"] == 1:
                raise ValueError("Ova dispozicija je JN dispozicija.")
            if stara is not None and stara["kolicina_eff"] is not None:
                raise ValueError(
                    "Dispozicija je trajno zatvorena i ne može se uređivati."
                )
            otpremljeno = conn.execute(
                """
                SELECT COALESCE(SUM(kolicina), 0) AS otpremljeno FROM otprema
                WHERE dispozicija_id = ? AND ponistena = 0
                """,
                (zapis_id,),
            ).fetchone()["otpremljeno"]
            if float(vrijednosti["kolicina"]) + 1e-9 < float(otpremljeno):
                raise ValueError("Količina ne može biti manja od već otpremljene količine.")
        if vrijednosti["status"] == "zatvorena" and (
            stara is None or stara["status"] != "zatvorena"
        ):
            raise ValueError(
                "Dispoziciju zatvori gumbom 'Zatvori dispoziciju' kako bi se "
                "ostatak vratio ugovoru."
            )
        ugovor_id = vrijednosti.get("ugovor_id")
        if ugovor_id is None:
            raise GreskaForme("Dispozicija mora biti vezana na ugovor.", "ugovor_id")
        ugovor = conn.execute(
            "SELECT id, kupac_id FROM ugovor WHERE id = ?", (ugovor_id,)
        ).fetchone()
        if ugovor is None:
            raise ValueError("Odabrani ugovor ne postoji.")
        if ugovor["kupac_id"] != vrijednosti["kupac_id"]:
            raise ValueError("Odabrani ugovor pripada drugom kupcu.")
        neuskladenost = _opis_neuskladenosti_ugovora(conn, ugovor_id, vrijednosti)
        if neuskladenost:
            if not potvrda_ugovora:
                raise ValueError(
                    "Ugovor ne odgovara godini, vrsti, klasi i tipu dispozicije "
                    f"({neuskladenost}). Potvrdi nastavak u skočnom prozoru."
                )
            tko = korisnik["ime"] if korisnik else "nepoznati korisnik"
            upozorenja.append(
                f"Potvrđeno odstupajuće povezivanje s ugovorom #{ugovor_id} "
                f"({neuskladenost}). Odobrio: {tko}."
            )
        raspolozivo = _preostalo_ugovora(conn, ugovor_id, zapis_id)
        if float(vrijednosti["kolicina"]) > raspolozivo + 1e-9:
            raise GreskaForme(f"Na ugovoru je raspoloživo još {raspolozivo:.2f} m3.", "kolicina")
        return " ".join(upozorenja) or None

    if kljuc in OTPREMNI_ZAPISI:
        try:
            _provjeri_jedinstveno(
                conn, "otprema", "broj_popratnice", vrijednosti["broj_popratnice"], zapis_id
            )
        except ValueError as exc:
            raise GreskaForme(str(exc), "broj_popratnice") from exc
        dispozicija_id = vrijednosti["dispozicija_id"]
        dispozicija = conn.execute(
            """
            SELECT d.id, d.status, d.kupac_id, d.sumarija_id, d.javna_nabava, d.jn_id
            FROM dispozicija d WHERE d.id = ?
            """,
            (dispozicija_id,),
        ).fetchone()
        if dispozicija is None:
            raise ValueError("Odabrana dispozicija ne postoji.")
        if kljuc == "jn_popratnice" and (
            dispozicija["javna_nabava"] != 1 or dispozicija["jn_id"] is None
        ):
            raise ValueError("Odabrana dispozicija nije JN dispozicija.")
        if kljuc == "otpreme" and dispozicija["javna_nabava"] == 1:
            raise ValueError("Odabrana dispozicija je JN dispozicija.")
        if (
            korisnik is not None
            and korisnik["uloga"] == "sumarija"
            and dispozicija["sumarija_id"] != korisnik["sumarija_id"]
        ):
            raise ValueError("Ova dispozicija pripada drugoj šumariji.")
        if _kupac_blokiran(conn, dispozicija["kupac_id"]):
            raise ValueError("Kupac je blokiran i ne može primiti otpremu.")
        if vrijednosti["ponistena"] == 1:
            if not vrijednosti.get("ponistena_razlog"):
                raise ValueError("Razlog poništenja je obavezan.")
        else:
            vrijednosti["ponistena_razlog"] = None
            if dispozicija["status"] != "otvorena":
                raise ValueError("Dispozicija je zatvorena i ne prima nove otpreme.")
            raspolozivo = _preostalo_dispozicije(conn, dispozicija_id, zapis_id)
            if float(vrijednosti["kolicina"]) > raspolozivo + 1e-9:
                raise GreskaForme(f"Na dispoziciji je raspoloživo još {raspolozivo:.2f} m3.", "kolicina")
        return

    if kljuc == "jn":
        if not _dopustena_opcija(
            conn, KONFIG["jn"]["polja"][1], vrijednosti["kupac_id"], None
        ):
            raise ValueError("Odabrani kupac nije dostupan.")
        if not _dopustena_opcija(
            conn, KONFIG["jn"]["polja"][2], vrijednosti["sumarija_id"], None
        ):
            raise ValueError("Odabrana šumarija nije dostupna.")
        dupliciran = conn.execute(
            """
            SELECT id FROM jn
            WHERE upper(trim(broj)) = upper(trim(?))
              AND kupac_id = ? AND sumarija_id = ? AND (? IS NULL OR id != ?)
            """,
            (
                vrijednosti["broj"],
                vrijednosti["kupac_id"],
                vrijednosti["sumarija_id"],
                zapis_id,
                zapis_id,
            ),
        ).fetchone()
        if dupliciran is not None:
            raise ValueError("JN s tim brojem već postoji za ovog kupca i šumariju.")
        return

    if kljuc == "javno_nadmetanje":
        _provjeri_jedinstveno(
            conn, "dispozicija", "broj", vrijednosti["broj"], zapis_id
        )
        if zapis_id is not None:
            postojeca = conn.execute(
                "SELECT javna_nabava FROM dispozicija WHERE id = ?", (zapis_id,)
            ).fetchone()
            if postojeca is None or postojeca["javna_nabava"] != 1:
                raise ValueError("Ova dispozicija nije JN dispozicija.")
        jn = conn.execute(
            """
            SELECT id, kupac_id, sumarija_id, placeno, datum_otvaranja
            FROM jn WHERE id = ?
            """,
            (vrijednosti["jn_id"],),
        ).fetchone()
        if jn is None:
            raise ValueError("Odabrano javno nadmetanje ne postoji.")
        if vrijednosti["sumarija_id"] != jn["sumarija_id"]:
            raise ValueError("Dispozicija mora pripadati šumariji s javnog nadmetanja.")
        if vrijednosti["kupac_id"] != jn["kupac_id"]:
            raise ValueError("Kupac mora odgovarati odabranom javnom nadmetanju.")
        if _kupac_blokiran(conn, vrijednosti["kupac_id"]):
            raise ValueError("Kupac je blokiran i ne može dobiti novu dispoziciju.")
        if _jn_rok_prekoracen(jn):
            raise ValueError(
                f"Rok od {JN_ROK_DANA} dana je istekao i javno nadmetanje nije plaćeno "
                "— nova dispozicija nije dozvoljena."
            )
        upozorenja: list[str] = []
        if not _postoji_vrsta_klasa(
            conn, vrijednosti["vrsta_id"], vrijednosti["klasa_id"], vrijednosti["tip"]
        ):
            upozorenja.append(
                "Upozorenje: kombinacija vrste, klase i tipa nije u šifrarniku; "
                "dispozicija je ipak spremljena."
            )
        otpremljeno = 0.0
        if zapis_id is not None:
            stara = conn.execute(
                "SELECT kolicina FROM dispozicija WHERE id = ?", (zapis_id,)
            ).fetchone()
            if stara is not None:
                otpremljeno = float(stara["kolicina"]) - _preostalo_dispozicije(
                    conn, zapis_id
                )
        if float(vrijednosti["kolicina"]) + 1e-9 < otpremljeno:
            raise ValueError("Količina ne može biti manja od već otpremljene količine.")
        preostalo = float(vrijednosti["kolicina"]) - otpremljeno
        if vrijednosti["status"] == "zatvorena" and preostalo > 1e-9:
            raise ValueError(
                "JN dispozicija može se zatvoriti samo kada je preostala količina 0."
            )
        vrijednosti["javna_nabava"] = 1
        vrijednosti["ugovor_id"] = None
        return " ".join(upozorenja) or None

    if kljuc == "blokade":
        if not _dopustena_opcija(
            conn, KONFIG["blokade"]["polja"][0], vrijednosti["kupac_id"], None
        ):
            raise ValueError("Odabrani kupac nije dostupan.")
        if not _dopustena_opcija(
            conn, KONFIG["blokade"]["polja"][1], vrijednosti["korisnik_id"], None
        ):
            raise ValueError("Odabrani korisnik nije dostupan.")
        if vrijednosti.get("blokada_od") is None:
            raise ValueError("Blokada mora imati datum od.")
        if (
            vrijednosti.get("blokada_do") is not None
            and vrijednosti["blokada_do"] < vrijednosti["blokada_od"]
        ):
            raise ValueError("Datum do mora biti nakon datuma od.")


def _audit(
    conn: sqlite3.Connection,
    entitet: str,
    entitet_id: int,
    radnja: str,
    opis: str | None = None,
    korisnik_id: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO audit (entitet, entitet_id, radnja, opis, korisnik_id, datum)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (entitet, entitet_id, radnja, opis, korisnik_id, date.today().isoformat()),
    )


def _azuriraj_status_dispozicije(conn: sqlite3.Connection, dispozicija_id: int) -> None:
    red = conn.execute(
        """
        SELECT COALESCE(kolicina_eff, kolicina) AS kolicina, kolicina_eff, status
        FROM dispozicija WHERE id = ?
        """,
        (dispozicija_id,),
    ).fetchone()
    if red is None or red["kolicina_eff"] is not None:
        return
    otpremljeno = conn.execute(
        """
        SELECT COALESCE(SUM(kolicina), 0) AS kolicina FROM otprema
        WHERE dispozicija_id = ? AND ponistena = 0
        """,
        (dispozicija_id,),
    ).fetchone()["kolicina"]
    if float(otpremljeno) + 1e-9 >= float(red["kolicina"]):
        if red["status"] != "zatvorena":
            conn.execute(
                "UPDATE dispozicija SET status = 'zatvorena', closed_at = ? WHERE id = ?",
                (date.today().isoformat(), dispozicija_id),
            )
    elif red["status"] == "zatvorena":
        conn.execute(
            "UPDATE dispozicija SET status = 'otvorena', closed_at = NULL WHERE id = ?",
            (dispozicija_id,),
        )


def _obrazac(
    conn: sqlite3.Connection,
    kljuc: str,
    red: dict[str, Any] | None,
    sumarija_id: int | None = None,
    vrijednosti_override: dict[str, Any] | None = None,
    greska_polje: str | None = None,
) -> dict[str, Any]:
    config = KONFIG[kljuc]
    zapis_id = red["id"] if red else None
    polja: list[dict[str, Any]] = []
    for polje_def in config["polja"]:
        ime = polje_def["ime"]
        trenutno = red[ime] if red else polje_def["zadano"]
        if vrijednosti_override is not None and ime in vrijednosti_override:
            sirovo = vrijednosti_override[ime]
            if polje_def["tip"] == "checkbox":
                trenutno = sirovo in (1, "1", True, "on", "true")
            elif sirovo in (None, ""):
                trenutno = None
            else:
                trenutno = sirovo
        unos: dict[str, Any] = {
            "ime": ime,
            "natpis": polje_def["natpis"],
            "tip": polje_def["tip"],
            "obavezan": polje_def["obavezan"],
            "greska": greska_polje == ime,
        }
        if polje_def["tip"] == "checkbox":
            unos["checked"] = bool(trenutno)
        elif polje_def["tip"] in {"select", "kupac", "dispozicija"}:
            trenutni_opt = trenutno
            try:
                trenutni_opt = int(trenutno) if trenutno not in (None, "") and polje_def.get("fiksne") is None else trenutno
            except (TypeError, ValueError):
                pass
            unos["opcije"] = _opcije(conn, polje_def, trenutni_opt, sumarija_id)
            if polje_def["tip"] in {"kupac", "dispozicija"}:
                odabrana = next(
                    (opcija for opcija in unos["opcije"] if opcija["value"] == str(trenutno)),
                    None,
                )
                if odabrana is not None:
                    unos["prikaz"] = odabrana["label"]
                    unos["vrijednost"] = str(trenutno)
                elif polje_def["tip"] == "kupac":
                    unos["prikaz"] = "" if trenutno is None else str(trenutno)
                    unos["vrijednost"] = "" if trenutno is None else str(trenutno)
                else:
                    unos["prikaz"] = str(vrijednosti_override.get(ime + "_prikaz", "")) if vrijednosti_override else ""
                    unos["vrijednost"] = "" if trenutno is None else str(trenutno)
        else:
            unos["vrijednost"] = "" if trenutno is None else str(trenutno)
        polja.append(unos)

    akcija = f"/radni/{kljuc}/novo" if red is None else f"/radni/{kljuc}/{zapis_id}/izmijeni"
    return {
        "id": f"obrazak-{kljuc}-{zapis_id if zapis_id is not None else 'novi'}",
        "kljuc": kljuc,
        "zapis_id": zapis_id,
        "akcija": akcija,
        "akcija_brisanja": None if red is None else f"/radni/{kljuc}/{zapis_id}/obrisi",
        "gumb": "Dodaj zapis" if red is None else "Spremi izmjene",
        "polja": polja,
        "greska_polje": greska_polje,
    }


STRANICA_VELICINA = 20


def _broj_stranice(request: Request) -> int:
    try:
        return max(1, int(request.query_params.get("stranica", "1")))
    except ValueError:
        return 1


def _decimal_filter(request: Request, ime: str) -> float | None:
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


def _redoslijed(kljuc: str, sort: str, smjer: str, uloga: str) -> str:
    dopusteno = SORT_OPCIJE[kljuc]
    if uloga == "sumarija" and kljuc in SORT_SUMARIJA and sort not in SORT_SUMARIJA[kljuc]:
        sort = ""
    stupac = dopusteno.get(sort) if sort else None
    if stupac is None:
        return f"ORDER BY {SORT_ZADANO[kljuc]}"
    smjer_sql = "DESC" if smjer == "desc" else "ASC"
    return f"ORDER BY {stupac} {smjer_sql}, {SORT_TIE[kljuc]}"


def _dispozicije_filteri(request: Request, scope_id: int | None) -> dict[str, Any]:
    pretraga = _parametar(request, "pretraga")
    status = _parametar(request, "dis_status")
    smjer = _parametar(request, "dis_smjer")
    return {
        "dis_pretraga": _parametar(request, "dis_pretraga") or pretraga,
        "dis_status": status if status in {"otvorena", "zatvorena"} else "",
        "dis_sumarija_id": scope_id if scope_id is not None else _cijeli_parametar(request, "dis_sumarija_id"),
        "dis_min_kolicina": _decimal_filter(request, "dis_min_kolicina"),
        "dis_sort": _parametar(request, "dis_sort"),
        "dis_smjer": smjer if smjer in {"asc", "desc"} else "asc",
    }


def _uvjeti_dispozicije(
    filteri_d: dict[str, Any], scope_id: int | None
) -> tuple[str, list[Any]]:
    uvjeti: list[str] = ["d.javna_nabava = 0"]
    parametri: list[Any] = []
    if scope_id is not None:
        uvjeti.append("d.sumarija_id = ?")
        parametri.append(scope_id)
    uvjet, dodatni = _uvjet_like(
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


def _jn_dispozicije_filteri(request: Request, scope_id: int | None) -> dict[str, Any]:
    status = _parametar(request, "jnk_status")
    smjer = _parametar(request, "jnk_smjer")
    return {
        "jnk_pretraga": _parametar(request, "jnk_pretraga"),
        "jnk_sumarija_id": scope_id if scope_id is not None else _cijeli_parametar(request, "jnk_sumarija_id"),
        "jnk_status": status if status in {"otvorena", "zatvorena"} else "",
        "jnk_sort": _parametar(request, "jnk_sort"),
        "jnk_smjer": smjer if smjer in {"asc", "desc"} else "asc",
    }


def _otpreme_filteri(request: Request, prefiks: str) -> dict[str, Any]:
    ponistena = _parametar(request, f"{prefiks}_ponistena")
    smjer = _parametar(request, f"{prefiks}_smjer")
    return {
        f"{prefiks}_pretraga": _parametar(request, f"{prefiks}_pretraga")
        or _parametar(request, "pretraga"),
        f"{prefiks}_ponistena": ponistena if ponistena in {"0", "1"} else "",
        f"{prefiks}_min_kolicina": _decimal_filter(request, f"{prefiks}_min_kolicina"),
        f"{prefiks}_sort": _parametar(request, f"{prefiks}_sort"),
        f"{prefiks}_smjer": smjer if smjer in {"asc", "desc"} else "asc",
    }


def _uvjeti_otpreme(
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
    uvjet, dodatni = _uvjet_like(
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


def _dispozicije_za_ispis(request: Request, korisnik: dict[str, Any]) -> list[dict[str, Any]]:
    uloga = korisnik["uloga"]
    scope_id = korisnik.get("sumarija_id") if uloga == "sumarija" else None
    filteri_d = _dispozicije_filteri(request, scope_id)
    uvjet, parametri = _uvjeti_dispozicije(filteri_d, scope_id)
    redoslijed = _redoslijed(
        "dispozicije", filteri_d["dis_sort"], filteri_d["dis_smjer"], uloga
    )
    with db.connect() as conn:
        redovi = conn.execute(
            f"{ODABIR_D} {uvjet} {redoslijed}", parametri
        ).fetchall()
    return [dict(red) for red in redovi]


def _pdf_url(request: Request) -> str:
    dopusteni = {
        "sekcija",
        "pretraga",
        "dis_pretraga",
        "dis_status",
        "dis_sumarija_id",
        "dis_min_kolicina",
        "dis_sort",
        "dis_smjer",
    }
    parametri = {
        ime: vrijednost
        for ime, vrijednost in request.query_params.items()
        if ime in dopusteni
    }
    parametri["sekcija"] = "dispozicije"
    return "/radni/dispozicije/ispis-pdf?" + urlencode(parametri)


def _jn_dispozicije_za_ispis(
    request: Request, korisnik: dict[str, Any]
) -> list[dict[str, Any]]:
    uloga = korisnik["uloga"]
    scope_id = korisnik.get("sumarija_id") if uloga == "sumarija" else None
    filteri_jnk = _jn_dispozicije_filteri(request, scope_id)
    uvjeti = ["d.javna_nabava = 1", "d.jn_id IS NOT NULL"]
    parametri: list[Any] = []
    if scope_id is not None:
        uvjeti.append("d.sumarija_id = ?")
        parametri.append(scope_id)
    uvjet, dodatni = _uvjet_like(
        filteri_jnk["jnk_pretraga"], ["d.broj", "j.broj", "k.naziv", "s.naziv"]
    )
    if uvjet:
        uvjeti.append(uvjet)
        parametri.extend(dodatni)
    if filteri_jnk["jnk_status"]:
        uvjeti.append("d.status = ?")
        parametri.append(filteri_jnk["jnk_status"])
    if filteri_jnk["jnk_sumarija_id"] is not None:
        uvjeti.append("d.sumarija_id = ?")
        parametri.append(filteri_jnk["jnk_sumarija_id"])
    with db.connect() as conn:
        redovi = conn.execute(
            f"""
            SELECT d.id, d.broj, j.broj AS jn_broj, d.kolicina, d.napomena,
                   k.naziv AS kupac, k.blokiran AS kupac_blokiran,
                   v.kod AS vrsta, kl.kod AS klasa, d.tip,
                   {PREOSTALO_D} AS preostalo
            FROM dispozicija d
            JOIN jn j ON j.id = d.jn_id
            JOIN kupac k ON k.id = d.kupac_id
            JOIN sumarija s ON s.id = d.sumarija_id
            JOIN vrsta v ON v.id = d.vrsta_id
            JOIN klasa kl ON kl.id = d.klasa_id
            WHERE {" AND ".join(uvjeti)}
            ORDER BY j.datum_otvaranja DESC, d.id DESC
            """,
            parametri,
        ).fetchall()
    return [dict(red) for red in redovi]


def _pdf_url_jn(request: Request) -> str:
    dopusteni = {"sekcija", "jnk_pretraga", "jnk_status", "jnk_sumarija_id"}
    parametri = {
        ime: vrijednost
        for ime, vrijednost in request.query_params.items()
        if ime in dopusteni
    }
    parametri["sekcija"] = "javno_nadmetanje"
    return "/radni/javno_nadmetanje/ispis-pdf?" + urlencode(parametri)


def _pdf_url_ugovori(request: Request) -> str:
    parametri = {
        ime: vrijednost
        for ime, vrijednost in request.query_params.items()
        if ime == "sekcija" or ime.startswith("ug_")
    }
    parametri["sekcija"] = "ugovori"
    return "/radni/ugovori/ispis-pdf?" + urlencode(parametri)


def _skrati_za_pdf(tekst: Any, font: str, velicina: float, max_sirina: float) -> str:
    izlaz = "" if tekst is None else str(tekst)
    if pdfmetrics.stringWidth(izlaz, font, velicina) <= max_sirina:
        return izlaz
    while izlaz and pdfmetrics.stringWidth(izlaz + "...", font, velicina) > max_sirina:
        izlaz = izlaz[:-1]
    return izlaz + "..."


def _wrap_za_pdf(
    tekst: Any, font: str, velicina: float, max_sirina: float
) -> list[str]:
    rijeci = str(tekst or "-").split()
    if not rijeci:
        return ["-"]
    linije: list[str] = []
    trenutna = ""
    for rijec in rijeci:
        kandidat = f"{trenutna} {rijec}".strip()
        if pdfmetrics.stringWidth(kandidat, font, velicina) <= max_sirina:
            trenutna = kandidat
            continue
        if trenutna:
            linije.append(trenutna)
            trenutna = ""
        while rijec and pdfmetrics.stringWidth(rijec, font, velicina) > max_sirina:
            broj_znakova = len(rijec)
            while (
                broj_znakova > 1
                and pdfmetrics.stringWidth(rijec[:broj_znakova] + "...", font, velicina)
                > max_sirina
            ):
                broj_znakova -= 1
            linije.append(rijec[:broj_znakova])
            rijec = rijec[broj_znakova:]
        trenutna = rijec
    if trenutna:
        linije.append(trenutna)
    return linije or ["-"]


def _mjera_za_pdf(vrijednost: Any) -> str:
    try:
        broj = float(vrijednost)
    except (TypeError, ValueError):
        return "-"
    return f"{broj:.2f}".replace(".", ",")


def _pdf_dispozicije(
    redovi: list[dict[str, Any]],
    korisnik: dict[str, Any],
    *,
    pokazi_jn: bool = False,
) -> bytes:
    izlaz = BytesIO()
    velicina_stranice = landscape(A4) if pokazi_jn else A4
    pdf = canvas.Canvas(izlaz, pagesize=velicina_stranice, pageCompression=0)
    sirina_stranice, visina_stranice = velicina_stranice
    margina = 36
    y = visina_stranice - margina
    font = "Vera"
    velicina = 9
    visina_zaglavlja = 20
    razmak_linija = 11
    if pokazi_jn:
        stupci = [
            ("JN", 90, "left"),
            ("Broj dispozicije", 85, "left"),
            ("Kupac", 170, "left"),
            ("Vrsta/klasa", 130, "left"),
            ("Količina", 55, "right"),
            ("Preostalo", 55, "right"),
            ("Napomena", 184, "left"),
        ]
        sirina_jn = 90
        sirina_broja = 85
        sirina_kupca_stupac = 170
        sirina_vrste_stupac = 130
        sirina_kupca_tekst = 165
        sirina_vrste_tekst = 125
        sirina_kolicine = 55
        sirina_preostalog = 55
        sirina_napomene_stupac = 184
        sirina_napomene_tekst = 179
        naslov = "Ispis JN dispozicija"
        prazna_poruka = "Nema JN dispozicija za odabrane filtere."
    else:
        stupci = [
            ("Broj dispozicije", 86, "left"),
            ("Kupac", 175, "left"),
            ("Vrsta/klasa", 145, "left"),
            ("Količina", 55, "right"),
            ("Preostalo", 62, "right"),
        ]
        sirina_jn = 0
        sirina_broja = 86
        sirina_kupca_stupac = 175
        sirina_vrste_stupac = 145
        sirina_kupca_tekst = 165
        sirina_vrste_tekst = 135
        sirina_kolicine = 55
        sirina_preostalog = 62
        naslov = "Ispis dispozicija"
        prazna_poruka = "Nema dispozicija za odabrane filtere."
    ukupna_sirina = sum(stupac[1] for stupac in stupci)
    sirina_stop = pdfmetrics.stringWidth("STOP", "Helvetica-Bold", velicina)

    def zaglavlje_tablice() -> None:
        nonlocal y
        pdf.setFillColor(colors.HexColor("#e8edf3"))
        pdf.rect(margina, y - visina_zaglavlja, ukupna_sirina, visina_zaglavlja, fill=1, stroke=1)
        pdf.setFillColor(colors.black)
        pdf.setFont(font, velicina)
        x = margina
        for naziv, sirina, poravnanje in stupci:
            sirina_teksta = pdfmetrics.stringWidth(naziv, font, velicina)
            if poravnanje == "right":
                pdf.drawString(x + sirina - 5 - sirina_teksta, y - 13, naziv)
            else:
                pdf.drawString(x + 5, y - 13, naziv)
            x += sirina
        y -= visina_zaglavlja

    pdf.setTitle(naslov)
    pdf.setFont("Helvetica", 11)
    pdf.drawString(margina, y, naslov)
    y -= 18
    pdf.setFillColor(colors.HexColor("#9b1c1c"))
    pdf.setFont("Helvetica", velicina)
    pdf.drawString(
        margina, y, f"Ispis: {datetime.now().strftime('%d.%m.%Y. %H:%M:%S')}"
    )
    pdf.setFillColor(colors.black)
    y -= 14
    pdf.setFont(font, velicina)
    dodatno = []
    if korisnik.get("sumarija_naziv"):
        dodatno.append(f"Šumarija: {korisnik['sumarija_naziv']}")
    dodatno.append(f"Broj zapisa: {len(redovi)}")
    pdf.drawString(margina, y, " | ".join(dodatno))
    y -= 16
    zaglavlje_tablice()

    for red in redovi:
        blokiran = bool(red.get("kupac_blokiran"))
        broj = str(red.get("broj") or "-")
        kupac_linije = _wrap_za_pdf(
            red.get("kupac") or "-", font, velicina, sirina_kupca_tekst
        )
        vrsta_linije = _wrap_za_pdf(
            f"{red.get('vrsta') or '-'}-{red.get('klasa') or '-'}-{red.get('tip') or '-'}",
            font,
            velicina,
            sirina_vrste_tekst,
        )
        napomena_linije = (
            _wrap_za_pdf(red.get("napomena") or "-", font, velicina, sirina_napomene_tekst)
            if pokazi_jn
            else ["-"]
        )
        broj_linija = max(len(kupac_linije), len(vrsta_linije), len(napomena_linije), 1)
        visina_retka = max(18, 6 + broj_linija * razmak_linija)
        if y < margina + visina_retka:
            pdf.showPage()
            y = visina_stranice - margina
            zaglavlje_tablice()
        pdf.setFont(font, velicina)
        pdf.rect(margina, y - visina_retka, ukupna_sirina, visina_retka, fill=0, stroke=1)
        x = margina
        if pokazi_jn:
            jn_tekst = _skrati_za_pdf(
                red.get("jn_broj") or "-", font, velicina, sirina_jn - 10
            )
            pdf.drawString(x + 5, y - 13, jn_tekst)
            x += sirina_jn

        razmak = sirina_stop + 4 if blokiran else 0
        broj_tekst = _skrati_za_pdf(
            broj, font, velicina, sirina_broja - 10 - razmak
        )
        pdf.drawString(x + 5, y - 13, broj_tekst)
        if blokiran:
            pdf.setFont("Helvetica-Bold", velicina)
            pdf.setFillColor(colors.HexColor("#9b1c1c"))
            pdf.drawString(
                x + 5 + pdfmetrics.stringWidth(broj_tekst, font, velicina) + 4,
                y - 13,
                "STOP",
            )
            pdf.setFillColor(colors.black)
            pdf.setFont(font, velicina)
        x += sirina_broja

        for indeks, linija in enumerate(kupac_linije):
            pdf.drawString(x + 5, y - 13 - indeks * razmak_linija, linija)
        x += sirina_kupca_stupac

        for indeks, linija in enumerate(vrsta_linije):
            pdf.drawString(x + 5, y - 13 - indeks * razmak_linija, linija)
        x += sirina_vrste_stupac

        for sirina, vrijednost in (
            (sirina_kolicine, _mjera_za_pdf(red.get("kolicina"))),
            (sirina_preostalog, _mjera_za_pdf(red.get("preostalo"))),
        ):
            sirina_teksta = pdfmetrics.stringWidth(vrijednost, font, velicina)
            pdf.drawString(x + sirina - 5 - sirina_teksta, y - 13, vrijednost)
            x += sirina

        if pokazi_jn:
            for indeks, linija in enumerate(napomena_linije):
                pdf.drawString(x + 5, y - 13 - indeks * razmak_linija, linija)
            x += sirina_napomene_stupac

        y -= visina_retka

    if not redovi:
        pdf.setFont(font, velicina)
        pdf.drawString(margina + 5, y - 13, prazna_poruka)
    pdf.save()
    return izlaz.getvalue()


def build_context(
    request: Request,
    poruka: str | None = None,
    greska: str | None = None,
    uneseno: dict[str, Any] | None = None,
    upozorenje: str | None = None,
    sekcija: str | None = None,
    izvoz: bool = False,
) -> dict[str, Any]:
    korisnik = auth.trenutni_korisnik(request)
    uloga = korisnik["uloga"] if korisnik else "sumarija"
    scope_id = korisnik["sumarija_id"] if korisnik and uloga == "sumarija" else None
    stranica = _broj_stranice(request)

    def _par(ime: str) -> str:
        return request.query_params.get(ime, "").strip()

    def _cijeli(ime: str) -> int | None:
        try:
            return int(_par(ime))
        except ValueError:
            return None

    filteri: dict[str, dict[str, Any]] = {
        "ugovori": {
            "ug_pretraga": _par("ug_pretraga"),
            "ug_godina": _cijeli("ug_godina"),
            "ug_tip": _par("ug_tip") if _par("ug_tip") in {"TR", "PR"} else "",
            "ug_vrsta_id": _cijeli("ug_vrsta_id"),
            "ug_klasa_id": _cijeli("ug_klasa_id"),
            "ug_sort": _par("ug_sort"),
            "ug_smjer": _par("ug_smjer") if _par("ug_smjer") in {"asc", "desc"} else "asc",
        },
        "dokumenti": {
            "dok_pretraga": _par("dok_pretraga"),
            "dok_kupac_id": _cijeli("dok_kupac_id"),
            "dok_sort": _par("dok_sort"),
            "dok_smjer": _par("dok_smjer") if _par("dok_smjer") in {"asc", "desc"} else "asc",
        },
        "dispozicije": _dispozicije_filteri(request, scope_id),
        "otpreme": _otpreme_filteri(request, "otp"),
        "jn_popratnice": _otpreme_filteri(request, "jnp"),
        "blokade": {
            "blk_pretraga": _par("blk_pretraga"),
            "blk_sort": _par("blk_sort"),
            "blk_smjer": _par("blk_smjer") if _par("blk_smjer") in {"asc", "desc"} else "asc",
        },
        "jn": {
            "jn_pretraga": _par("jn_pretraga"),
            "jn_sumarija_id": _cijeli("jn_sumarija_id"),
            "jn_placeno": _par("jn_placeno") if _par("jn_placeno") in {"DA", "NE", "GARANCIJA"} else "",
            "jn_sort": _par("jn_sort"),
            "jn_smjer": _par("jn_smjer") if _par("jn_smjer") in {"asc", "desc"} else "asc",
        },
        "javno_nadmetanje": _jn_dispozicije_filteri(request, scope_id),
    }

    def _stranica_url(kljuc: str, broj: int) -> str:
        parametri: dict[str, Any] = {"sekcija": kljuc, "stranica": broj}
        parametri.update(
            {ime: vrijednost for ime, vrijednost in filteri[kljuc].items() if vrijednost not in (None, "")}
        )
        return "/radni?" + urlencode(parametri)

    prefiksi = {
        "ugovori": "ug",
        "dokumenti": "dok",
        "dispozicije": "dis",
        "otpreme": "otp",
        "jn_popratnice": "jnp",
        "blokade": "blk",
        "jn": "jn",
        "javno_nadmetanje": "jnk",
    }

    def _sort_url(kljuc: str, stupac: str) -> str:
        prefiks = prefiksi[kljuc]
        parametri: dict[str, Any] = {"sekcija": kljuc}
        parametri.update(
            {ime: vrijednost for ime, vrijednost in filteri[kljuc].items() if vrijednost not in (None, "")}
        )
        trenutni = filteri[kljuc][f"{prefiks}_sort"]
        smjer = "desc" if trenutni == stupac and filteri[kljuc][f"{prefiks}_smjer"] == "asc" else "asc"
        parametri[f"{prefiks}_sort"] = stupac
        parametri[f"{prefiks}_smjer"] = smjer
        return "/radni?" + urlencode(parametri)

    sort_urls = {
        kljuc: {
            stupac: _sort_url(kljuc, stupac)
            for stupac in sortovi
        }
        for kljuc, sortovi in SORT_OPCIJE.items()
        if uloga != "sumarija" or kljuc in SORT_SUMARIJA
    }
    for kljuc, sortovi in SORT_SUMARIJA.items():
        if uloga == "sumarija":
            sort_urls[kljuc] = {
                stupac: _sort_url(kljuc, stupac) for stupac in SORT_OPCIJE[kljuc] if stupac in sortovi
            }

    sekcija_param = request.query_params.get("sekcija", "")
    try:
        uredi_id = int(request.query_params.get("uredi", ""))
    except ValueError:
        uredi_id = None
    novo_param = request.query_params.get("novo") == "1"

    if uloga == "sumarija":
        tabovi = [
            {"kljuc": "dispozicije", "naziv": "Moje dispozicije"},
            {"kljuc": "otpreme", "naziv": "Popratnice"},
            {"kljuc": "javno_nadmetanje", "naziv": "JN_dispozicije"},
            {"kljuc": "jn_popratnice", "naziv": "JN_popratnice"},
        ]
    else:
        tabovi = [
            {"kljuc": "ugovori", "naziv": "Ugovori"},
            {"kljuc": "dokumenti", "naziv": "Dokumenti"},
            {"kljuc": "jn", "naziv": "JN_STANJE"},
            {"kljuc": "javno_nadmetanje", "naziv": "JN_dispozicije"},
            {"kljuc": "jn_popratnice", "naziv": "JN_popratnice (pregled)"},
            {"kljuc": "dispozicije", "naziv": "Dispozicije"},
            {"kljuc": "otpreme", "naziv": "Popratnice" if uloga == "admin" else "Popratnice (pregled)"},
            {"kljuc": "blokade", "naziv": "STOP potvrde"},
        ]
    dopusteni_tabovi = {tab["kljuc"] for tab in tabovi}
    zadana_sekcija = "dispozicije" if uloga != "sumarija" and "dispozicije" in dopusteni_tabovi else tabovi[0]["kljuc"]
    aktivna_sekcija = sekcija_param if sekcija_param in dopusteni_tabovi else zadana_sekcija
    if (novo_param or uredi_id is not None) and sekcija_param in dopusteni_tabovi:
        aktivna_sekcija = sekcija_param
    if uneseno and uneseno.get("kljuc") in dopusteni_tabovi:
        aktivna_sekcija = uneseno["kljuc"]

    moze_pisati = {
        kljuc: (_smije_pisati(korisnik, kljuc)[0] if korisnik else False)
        for kljuc in KONFIG
    }

    podaci: dict[str, list[dict[str, Any]]] = {}
    brojevi: dict[str, int] = {}
    obrasci: dict[str, dict[str, Any]] = {}

    def _stranica_podataka(
        odabir: str,
        broj_upit: str,
        uvjet: str,
        parametri: list[Any],
        redoslijed: str,
    ) -> tuple[list[dict[str, Any]], int]:
        ukupno = int(conn.execute(f"{broj_upit} {uvjet}", parametri).fetchone()[0])
        limit = -1 if izvoz else STRANICA_VELICINA
        offset = 0 if izvoz else (stranica - 1) * STRANICA_VELICINA
        redovi = conn.execute(
            f"{odabir} {uvjet} {redoslijed} LIMIT ? OFFSET ?",
            (*parametri, limit, offset),
        ).fetchall()
        return [dict(red) for red in redovi], ukupno

    with db.connect() as conn:
        f_ug = filteri["ugovori"]
        uvjeti_u: list[str] = []
        parametri_u: list[Any] = []
        if scope_id is not None:
            uvjeti_u.append("0 = 1")
        uvjet, parametri = _uvjet_like(
            f_ug["ug_pretraga"], ["k.naziv", "v.kod", "kl.kod", "CAST(u.godina AS TEXT)"]
        )
        if uvjet:
            uvjeti_u.append(uvjet)
            parametri_u.extend(parametri)
        if f_ug["ug_godina"] is not None:
            uvjeti_u.append("u.godina = ?")
            parametri_u.append(f_ug["ug_godina"])
        if f_ug["ug_tip"]:
            uvjeti_u.append("u.tip = ?")
            parametri_u.append(f_ug["ug_tip"])
        if f_ug["ug_vrsta_id"] is not None:
            uvjeti_u.append("u.vrsta_id = ?")
            parametri_u.append(f_ug["ug_vrsta_id"])
        if f_ug["ug_klasa_id"] is not None:
            uvjeti_u.append("u.klasa_id = ?")
            parametri_u.append(f_ug["ug_klasa_id"])
        uvjet_u = "WHERE " + " AND ".join(uvjeti_u) if uvjeti_u else ""

        odabir_u = f"""
            SELECT u.id, u.godina, u.tip, u.kolicina_ugovorena, u.napomena,
                   k.naziv AS kupac, k.blokiran AS kupac_blokiran,
                   v.kod AS vrsta, kl.kod AS klasa,
                   {IZJAVE_SUM} AS izjave,
                   u.kolicina_ugovorena + {IZJAVE_SUM} AS ugovor_plus_izjave,
                   COALESCE((
                       SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
                   ), 0) AS napisano_dispozicija,
                   u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE((
                       SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
                   ), 0) AS za_napisati_disp,
                   u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE((
                       SELECT SUM(o.kolicina)
                       FROM otprema o
                       JOIN dispozicija d2 ON d2.id = o.dispozicija_id
                       WHERE d2.kupac_id = u.kupac_id AND d2.javna_nabava = 0 AND o.ponistena = 0
                   ), 0) AS za_otpremiti
            FROM ugovor u
            JOIN kupac k ON k.id = u.kupac_id
            JOIN vrsta v ON v.id = u.vrsta_id
            JOIN klasa kl ON kl.id = u.klasa_id
        """
        broj_u = """
            SELECT COUNT(*) FROM ugovor u
            JOIN kupac k ON k.id = u.kupac_id
            JOIN vrsta v ON v.id = u.vrsta_id
            JOIN klasa kl ON kl.id = u.klasa_id
        """
        podaci["ugovori"], brojevi["ugovori"] = _stranica_podataka(
            odabir_u, broj_u, uvjet_u, parametri_u,
            _redoslijed("ugovori", f_ug["ug_sort"], f_ug["ug_smjer"], uloga),
        )

        f_dis = filteri["dispozicije"]
        uvjet_d, parametri_d = _uvjeti_dispozicije(f_dis, scope_id)
        podaci["dispozicije"], brojevi["dispozicije"] = _stranica_podataka(
            ODABIR_D, BROJ_D, uvjet_d, parametri_d,
            _redoslijed("dispozicije", f_dis["dis_sort"], f_dis["dis_smjer"], uloga),
        )

        f_otp = filteri["otpreme"]
        uvjet_o, parametri_o = _uvjeti_otpreme(f_otp, scope_id, "otp", "otpreme")
        podaci["otpreme"], brojevi["otpreme"] = _stranica_podataka(
            ODABIR_O, BROJ_O, uvjet_o, parametri_o,
            _redoslijed("otpreme", f_otp["otp_sort"], f_otp["otp_smjer"], uloga),
        )

        f_jnp = filteri["jn_popratnice"]
        uvjet_jnp, parametri_jnp = _uvjeti_otpreme(
            f_jnp, scope_id, "jnp", "jn_popratnice"
        )
        podaci["jn_popratnice"], brojevi["jn_popratnice"] = _stranica_podataka(
            ODABIR_O, BROJ_O, uvjet_jnp, parametri_jnp,
            _redoslijed(
                "jn_popratnice",
                f_jnp["jnp_sort"],
                f_jnp["jnp_smjer"],
                uloga,
            ),
        )

        f_blk = filteri["blokade"]
        uvjeti_b = ["k.blokiran = 1"]
        parametri_b: list[Any] = []
        if scope_id is not None:
            uvjeti_b.append("0 = 1")
        uvjet, parametri = _uvjet_like(
            f_blk["blk_pretraga"],
            ["k.naziv", "COALESCE(k.oib, '')", "COALESCE(k.blokada_razlog, '')"],
        )
        if uvjet:
            uvjeti_b.append(uvjet)
            parametri_b.extend(parametri)
        uvjet_b = "WHERE " + " AND ".join(uvjeti_b)

        podaci["blokade"], brojevi["blokade"] = _stranica_podataka(
            """
            SELECT k.id AS kupac_id, k.naziv, k.oib, k.blokada_razlog,
                   k.blokada_od, k.blokada_do,
                   (SELECT COUNT(*) FROM stop_potvrda sp WHERE sp.kupac_id = k.id) AS potvrde
            FROM kupac k
            """,
            "SELECT COUNT(*) FROM kupac k",
            uvjet_b,
            parametri_b,
            _redoslijed("blokade", f_blk["blk_sort"], f_blk["blk_smjer"], uloga),
        )

        f_jn = filteri["jn"]
        uvjeti_j: list[str] = []
        parametri_j: list[Any] = []
        if scope_id is not None:
            uvjeti_j.append("0 = 1")
        uvjet, parametri = _uvjet_like(
            f_jn["jn_pretraga"], ["j.broj", "k.naziv", "COALESCE(k.oib, '')", "s.naziv"]
        )
        if uvjet:
            uvjeti_j.append(uvjet)
            parametri_j.extend(parametri)
        if f_jn["jn_sumarija_id"] is not None:
            uvjeti_j.append("j.sumarija_id = ?")
            parametri_j.append(f_jn["jn_sumarija_id"])
        if f_jn["jn_placeno"]:
            uvjeti_j.append("j.placeno = ?")
            parametri_j.append(f_jn["jn_placeno"])
        uvjet_j = "WHERE " + " AND ".join(uvjeti_j) if uvjeti_j else ""
        podaci["jn"], brojevi["jn"] = _stranica_podataka(
            """
            SELECT j.id, j.broj, j.datum_otvaranja, j.placeno, j.napomena,
                   k.naziv AS kupac, k.blokiran AS kupac_blokiran,
                   s.naziv AS sumarija, s.kod AS sumarija_kod,
                   COALESCE(SUM(d.kolicina), 0) AS kolicina_s_jn,
                   COALESCE(SUM(otp.otpremljeno), 0) AS ukupna_otprema,
                   GROUP_CONCAT(DISTINCT d.broj) AS broj_disp
            FROM jn j
            JOIN kupac k ON k.id = j.kupac_id
            JOIN sumarija s ON s.id = j.sumarija_id
            LEFT JOIN dispozicija d ON d.jn_id = j.id
            LEFT JOIN (
                SELECT dispozicija_id, SUM(kolicina) AS otpremljeno
                FROM otprema WHERE ponistena = 0 GROUP BY dispozicija_id
            ) otp ON otp.dispozicija_id = d.id
            """,
            """
            SELECT COUNT(*) FROM jn j
            JOIN kupac k ON k.id = j.kupac_id
            JOIN sumarija s ON s.id = j.sumarija_id
            """,
            uvjet_j,
            parametri_j,
            "GROUP BY j.id "
            + _redoslijed("jn", f_jn["jn_sort"], f_jn["jn_smjer"], uloga),
        )
        for red in podaci["jn"]:
            red["preostala_kolicina"] = float(red["kolicina_s_jn"]) - float(
                red["ukupna_otprema"]
            )
            red["prekoraceno"] = _jn_rok_prekoracen(red)

        f_jnk = filteri["javno_nadmetanje"]
        uvjeti_jnk = ["d.javna_nabava = 1"]
        parametri_jnk: list[Any] = []
        if scope_id is not None:
            uvjeti_jnk.append("d.sumarija_id = ?")
            parametri_jnk.append(scope_id)
        uvjet, parametri = _uvjet_like(
            f_jnk["jnk_pretraga"], ["d.broj", "j.broj", "k.naziv", "s.naziv"]
        )
        if uvjet:
            uvjeti_jnk.append(uvjet)
            parametri_jnk.extend(parametri)
        if f_jnk["jnk_status"]:
            uvjeti_jnk.append("d.status = ?")
            parametri_jnk.append(f_jnk["jnk_status"])
        if f_jnk["jnk_sumarija_id"] is not None:
            uvjeti_jnk.append("d.sumarija_id = ?")
            parametri_jnk.append(f_jnk["jnk_sumarija_id"])
        uvjet_jnk = "WHERE " + " AND ".join(uvjeti_jnk)
        podaci["javno_nadmetanje"], brojevi["javno_nadmetanje"] = _stranica_podataka(
            f"""
            SELECT d.id, d.broj, d.godina, d.kolicina, d.datum_izdavanja, d.status,
                   d.napomena,
                   j.broj AS jn_broj, j.datum_otvaranja, j.placeno,
                   k.naziv AS kupac, k.blokiran AS kupac_blokiran,
                   s.naziv AS sumarija, s.kod AS sumarija_kod,
                   v.kod AS vrsta, kl.kod AS klasa, d.tip,
                   COALESCE((
                       SELECT SUM(o.kolicina) FROM otprema o
                       WHERE o.dispozicija_id = d.id AND o.ponistena = 0
                   ), 0) AS otpremljeno,
                   {PREOSTALO_D} AS preostalo
            FROM dispozicija d
            JOIN jn j ON j.id = d.jn_id
            JOIN kupac k ON k.id = d.kupac_id
            JOIN sumarija s ON s.id = d.sumarija_id
            JOIN vrsta v ON v.id = d.vrsta_id
            JOIN klasa kl ON kl.id = d.klasa_id
            """,
            """
            SELECT COUNT(*) FROM dispozicija d
            JOIN jn j ON j.id = d.jn_id
            JOIN kupac k ON k.id = d.kupac_id
            JOIN sumarija s ON s.id = d.sumarija_id
            JOIN vrsta v ON v.id = d.vrsta_id
            JOIN klasa kl ON kl.id = d.klasa_id
            """,
            uvjet_jnk,
            parametri_jnk,
            _redoslijed(
                "javno_nadmetanje",
                f_jnk["jnk_sort"],
                f_jnk["jnk_smjer"],
                uloga,
            ),
        )

        f_dok = filteri["dokumenti"]
        uvjeti_dk: list[str] = []
        parametri_dk: list[Any] = []
        if scope_id is not None:
            uvjeti_dk.append("0 = 1")
        uvjet, parametri = _uvjet_like(
            f_dok["dok_pretraga"], ["k.naziv", "COALESCE(k.oib, '')"]
        )
        if uvjet:
            uvjeti_dk.append(uvjet)
            parametri_dk.extend(parametri)
        uvjet_dk = "WHERE " + " AND ".join(uvjeti_dk) if uvjeti_dk else ""
        podaci["dokumenti"], brojevi["dokumenti"] = _stranica_podataka(
            """
            SELECT k.id, k.naziv, k.oib, k.blokiran,
                   (SELECT COUNT(*) FROM ugovor u WHERE u.kupac_id = k.id) AS broj_ugovora,
                   (SELECT COUNT(*) FROM dokument d
                    JOIN ugovor u2 ON u2.id = d.ugovor_id
                    WHERE u2.kupac_id = k.id) AS broj_dokumenata
            FROM kupac k
            """,
            "SELECT COUNT(*) FROM kupac k",
            uvjet_dk,
            parametri_dk,
            _redoslijed("dokumenti", f_dok["dok_sort"], f_dok["dok_smjer"], uloga),
        )

        odabrani_kupac_id = f_dok["dok_kupac_id"]
        if odabrani_kupac_id is None and podaci["dokumenti"]:
            odabrani_kupac_id = int(podaci["dokumenti"][0]["id"])
        dokumenti_kupac: dict[str, Any] | None = None
        dokumenti_ugovori: list[dict[str, Any]] = []
        if odabrani_kupac_id is not None:
            kupac_red = conn.execute(
                "SELECT id, naziv, oib, blokiran FROM kupac WHERE id = ?",
                (odabrani_kupac_id,),
            ).fetchone()
            if kupac_red is not None:
                dokumenti_kupac = dict(kupac_red)
                dokumenti_ugovori = [
                    dict(red)
                    for red in conn.execute(
                        """
                        SELECT u.id, u.godina, u.tip, u.kolicina_ugovorena,
                               v.kod AS vrsta, kl.kod AS klasa
                        FROM ugovor u
                        JOIN vrsta v ON v.id = u.vrsta_id
                        JOIN klasa kl ON kl.id = u.klasa_id
                        WHERE u.kupac_id = ?
                        ORDER BY u.godina DESC, u.id DESC
                        """,
                        (odabrani_kupac_id,),
                    ).fetchall()
                ]

        def _unutar_dobivenog(kljuc: str, red: dict[str, Any]) -> bool:
            if kljuc == "dispozicije":
                if red["javna_nabava"] != 0:
                    return False
                return scope_id is None or red["sumarija_id"] == scope_id
            if kljuc in OTPREMNI_ZAPISI:
                dispozicija = conn.execute(
                    """
                    SELECT sumarija_id, javna_nabava, jn_id FROM dispozicija
                    WHERE id = ?
                    """,
                    (red["dispozicija_id"],),
                ).fetchone()
                if dispozicija is None:
                    return False
                if kljuc == "otpreme" and dispozicija["javna_nabava"] != 0:
                    return False
                if (
                    kljuc == "jn_popratnice"
                    and (
                        dispozicija["javna_nabava"] != 1
                        or dispozicija["jn_id"] is None
                    )
                ):
                    return False
                return scope_id is None or dispozicija["sumarija_id"] == scope_id
            if kljuc == "javno_nadmetanje":
                if red["javna_nabava"] != 1 or red["jn_id"] is None:
                    return False
                return scope_id is None or red["sumarija_id"] == scope_id
            if scope_id is None:
                return True
            return False

        fokusirani_ugovor_id = uredi_id
        if uneseno and uneseno.get("kljuc") == "ugovori" and uneseno.get("zapis_id") is not None:
            fokusirani_ugovor_id = uneseno["zapis_id"]
        izjave: dict[int, dict[str, Any]] = {}
        if fokusirani_ugovor_id is not None:
            redovi_izjava = conn.execute(
                """
                SELECT i.id, i.ugovor_id, i.iznos, i.datum, i.napomena
                FROM izjava i WHERE i.ugovor_id = ? ORDER BY i.datum, i.id
                """,
                (fokusirani_ugovor_id,),
            ).fetchall()
            izjave[fokusirani_ugovor_id] = {
                "redovi": [dict(red) for red in redovi_izjava],
                "ukupno": sum(float(red["iznos"]) for red in redovi_izjava),
            }

        dokumenti: dict[int, list[dict[str, Any]]] = {}
        ugovor_ids = {red["id"] for red in podaci["ugovori"]}
        ugovor_ids.update(red["id"] for red in dokumenti_ugovori)
        if fokusirani_ugovor_id is not None:
            ugovor_ids.add(fokusirani_ugovor_id)
        if ugovor_ids:
            zamjenici = ", ".join("?" for _ in ugovor_ids)
            redovi_dokumenata = conn.execute(
                f"""
                SELECT d.id, d.ugovor_id, d.naziv, d.velicina, d.upload_at,
                       k.ime AS korisnik_ime
                FROM dokument d
                LEFT JOIN korisnik k ON k.id = d.korisnik_id
                WHERE d.ugovor_id IN ({zamjenici})
                ORDER BY d.upload_at DESC, d.id DESC
                """,
                tuple(ugovor_ids),
            ).fetchall()
            for red in redovi_dokumenata:
                dokumenti.setdefault(red["ugovor_id"], []).append(dict(red))

        for kljuc in KONFIG:
            fokusirani_id = uredi_id
            override_novi = None
            override_uredi = None
            greska_polje = None
            if uneseno and uneseno.get("kljuc") == kljuc:
                greska_polje = uneseno.get("greska_polje")
                if uneseno.get("zapis_id") is not None:
                    fokusirani_id = uneseno["zapis_id"]
                    override_uredi = uneseno.get("vrijednosti")
                else:
                    override_novi = uneseno.get("vrijednosti")
            postojeci_redovi = []
            if (
                fokusirani_id is not None
                and kljuc != "blokade"
                and (sekcija_param == kljuc or uneseno is not None)
            ):
                red = conn.execute(
                    f"SELECT * FROM {KONFIG[kljuc]['tablica']} WHERE id = ?",
                    (fokusirani_id,),
                ).fetchone()
                if red is not None and _unutar_dobivenog(kljuc, dict(red)):
                    postojeci_redovi = [red]
            obrasci[kljuc] = {
                "novi": _obrazac(conn, kljuc, None, scope_id, override_novi, greska_polje if override_novi else None),
                "postojeci": [
                    _obrazac(conn, kljuc, red, scope_id, override_uredi, greska_polje if override_uredi else None) for red in postojeci_redovi
                ],
            }

        filter_opcije = {
            "godine": [
                int(red["godina"])
                for red in conn.execute("SELECT DISTINCT godina FROM ugovor ORDER BY godina DESC")
            ],
            "tipovi": TIP_OPCIJE,
            "statusi": STATUS_OPCIJE,
            "placena": PLACENO_OPCIJE,
            "vrste": [
                dict(red)
                for red in conn.execute("SELECT id, kod FROM vrsta WHERE aktivan = 1 ORDER BY kod")
            ],
            "klase": [
                dict(red)
                for red in conn.execute("SELECT id, kod FROM klasa WHERE aktivan = 1 ORDER BY kod")
            ],
            "sumarije": [
                dict(red)
                for red in conn.execute(
                    "SELECT id, kod, naziv FROM sumarija WHERE aktivan = 1 ORDER BY kod"
                )
            ],
        }

    if uneseno:
        kljuc = uneseno["kljuc"]
        zapis_id = uneseno["zapis_id"]
        obrazac = next(
            (
                obrazac
                for obrazac in obrasci[kljuc]["postojeci"]
                if obrazac["zapis_id"] == zapis_id
            ),
            None,
        ) if zapis_id is not None else obrasci[kljuc]["novi"]
        if obrazac is not None:
            for polje_def in obrazac["polja"]:
                ime = polje_def["ime"]
                sirovo = uneseno["vrijednosti"].get(ime)
                if polje_def["tip"] == "checkbox":
                    polje_def["checked"] = ime in uneseno["vrijednosti"]
                elif not isinstance(sirovo, str):
                    continue
                elif polje_def["tip"] == "select":
                    for opcija in polje_def["opcije"]:
                        opcija["selected"] = opcija["value"] == sirovo
                else:
                    polje_def["vrijednost"] = sirovo

    ukupno_stranica = {
        kljuc: max(1, math.ceil(broj / STRANICA_VELICINA))
        for kljuc, broj in brojevi.items()
    }
    stranice = {
        kljuc: {broj: _stranica_url(kljuc, broj) for broj in range(1, ukupno + 1)}
        for kljuc, ukupno in ukupno_stranica.items()
    }

    def _izvoz_url(kljuc: str) -> str:
        parametri: dict[str, Any] = {"sekcija": kljuc}
        parametri.update(
            {
                ime: vrijednost
                for ime, vrijednost in filteri[kljuc].items()
                if vrijednost not in (None, "")
            }
        )
        return "/radni/izvoz?" + urlencode(parametri)

    izvoz_urls = {kljuc: _izvoz_url(kljuc) for kljuc in filteri}

    return {
        "request": request,
        "korisnik": korisnik,
        "uloga": uloga,
        "tabovi": tabovi,
        "aktivna_sekcija": aktivna_sekcija,
        "moze_pisati": moze_pisati,
        "uredi_id": uredi_id,
        "sekcije": [
            {"kljuc": kljuc, "naziv": config["naziv"]}
            for kljuc, config in KONFIG.items()
        ],
        "podaci": podaci,
        "brojevi": brojevi,
        "ukupno_stranica": ukupno_stranica,
        "stranice": stranice,
        "stranica": stranica,
        "filteri": filteri,
        "filter_opcije": filter_opcije,
        "sort_urls": sort_urls,
        "pdf_url": _pdf_url(request),
        "pdf_url_jn": _pdf_url_jn(request),
        "pdf_url_ugovori": _pdf_url_ugovori(request),
        "izvoz_url": izvoz_urls.get(aktivna_sekcija, "/radni/izvoz"),
        "izvoz_urls": izvoz_urls,
        "obrasci": obrasci,
        "izjave": izjave,
        "dokumenti": dokumenti,
        "dokumenti_kupac": dokumenti_kupac,
        "dokumenti_ugovori": dokumenti_ugovori,
        "danas": date.today().isoformat(),
        "poruka": poruka,
        "upozorenje": upozorenje,
        "greska": greska,
    }


def _render(
    request: Request,
    poruka: str | None = None,
    greska: str | None = None,
    status_code: int = 200,
    podaci: dict[str, Any] | None = None,
    upozorenje: str | None = None,
):
    return templates.TemplateResponse(
        request=request,
        name="radni.html",
        context=build_context(request, poruka, greska, podaci, upozorenje),
        status_code=status_code,
    )


def _preusmjeravanje(kljuc: str, poruka: str, upozorenje: str | None = None):
    parametri: dict[str, str] = {"poruka": poruka}
    if upozorenje:
        parametri["upozorenje"] = upozorenje
    upit = urlencode(parametri)
    return RedirectResponse(url=f"/radni?{upit}#rad-{kljuc}", status_code=303)


def _poruka_integriteta(exc: sqlite3.IntegrityError) -> str:
    tekst = str(exc)
    if "ux_ugovor_kljuc" in tekst or "ugovor.godina" in tekst:
        return "Ugovor za tu godinu, kupca, vrstu, klasu i tip već postoji."
    if "ux_dispozicija_broj" in tekst or "dispozicija.broj" in tekst:
        return "Dispozicija s tim brojem već postoji."
    if "ux_otprema_broj_popratnice" in tekst or "otprema.broj_popratnice" in tekst:
        return "Popratnica s tim brojem već postoji."
    if "ux_jn_kljuc" in tekst or "jn.broj" in tekst:
        return "JN s tim brojem već postoji za ovog kupca i šumariju."
    if "FOREIGN KEY" in tekst:
        return "Odabrana povezana vrijednost ne postoji ili nije dostupna."
    if "CHECK" in tekst:
        return "Jedno ili više polja ima neispravnu vrijednost."
    return "Zapis nije spremljen zbog integriteta podataka."


def _spremi_blokadu(conn: sqlite3.Connection, vrijednosti: dict[str, Any]) -> int:
    cur = conn.execute(
        """
        INSERT INTO stop_potvrda (kupac_id, korisnik_id, datum, napomena)
        VALUES (?, ?, ?, ?)
        """,
        (
            vrijednosti["kupac_id"],
            vrijednosti["korisnik_id"],
            vrijednosti["datum"],
            vrijednosti["napomena"],
        ),
    )
    potvrda_id = int(cur.lastrowid)
    conn.execute(
        """
        UPDATE kupac
        SET blokiran = 1, blokada_razlog = ?, blokada_od = ?, blokada_do = ?
        WHERE id = ?
        """,
        (
            vrijednosti["blokada_razlog"],
            vrijednosti["blokada_od"],
            vrijednosti["blokada_do"],
            vrijednosti["kupac_id"],
        ),
    )
    _audit(
        conn,
        "stop_potvrda",
        potvrda_id,
        "kreiranje",
        f"STOP za kupca #{vrijednosti['kupac_id']}",
    )
    return potvrda_id


def _preusmjeravanje_ugovora(
    ugovor_id: int, poruka: str | None = None, greska: str | None = None
):
    parametri: dict[str, str] = {
        "sekcija": "ugovori",
        "uredi": str(ugovor_id),
    }
    if poruka:
        parametri["poruka"] = poruka
    if greska:
        parametri["greska"] = greska
    upit = urlencode(parametri)
    return RedirectResponse(url=f"/radni?{upit}#rad-ugovori", status_code=303)


def _provjeri_izjavu(conn: sqlite3.Connection, ugovor_id: int, promjena: float) -> None:
    ugovor = conn.execute(
        "SELECT kolicina_ugovorena FROM ugovor WHERE id = ?", (ugovor_id,)
    ).fetchone()
    if ugovor is None:
        raise ValueError("Ugovor ne postoji.")
    iznosi = conn.execute(
        "SELECT COALESCE(SUM(iznos), 0) AS iznos FROM izjava WHERE ugovor_id = ?",
        (ugovor_id,),
    ).fetchone()["iznos"]
    izdano = conn.execute(
        "SELECT COALESCE(SUM(COALESCE(kolicina_eff, kolicina)), 0) AS izdano "
        "FROM dispozicija WHERE ugovor_id = ?",
        (ugovor_id,),
    ).fetchone()["izdano"]
    if float(ugovor["kolicina_ugovorena"]) + float(iznosi) + promjena + 1e-9 < float(izdano):
        raise ValueError("Izjava bi smanjila ugovor ispod već izdanih dispozicija.")


@router.post("/radni/ugovori/{ugovor_id}/izjave/novo")
async def nova_izjava(ugovor_id: int, request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    smije, poruka_prava = _smije_pisati(korisnik, "ugovori")
    if not smije:
        return _render(request, greska=poruka_prava, status_code=403)

    forma = await request.form()
    try:
        iznos = _iznos(forma, "iznos", "Iznos izjave (m³)")
        datum = _datum(forma, "datum", "Datum izjave", False) or date.today().isoformat()
        napomena = _tekst(forma, "napomena", "Napomena", False)
        with db.connect() as conn:
            with db.transaction(conn):
                _provjeri_izjavu(conn, ugovor_id, iznos)
                cur = conn.execute(
                    """
                    INSERT INTO izjava (ugovor_id, iznos, datum, napomena, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ugovor_id,
                        iznos,
                        datum,
                        napomena,
                        korisnik["id"],
                        date.today().isoformat(),
                    ),
                )
                _audit(conn, "izjava", int(cur.lastrowid), "kreiranje", f"Ugovor #{ugovor_id}")
    except ValueError as exc:
        return _preusmjeravanje_ugovora(ugovor_id, greska=str(exc))
    except sqlite3.IntegrityError as exc:
        return _preusmjeravanje_ugovora(ugovor_id, greska=_poruka_integriteta(exc))
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    return _preusmjeravanje_ugovora(ugovor_id, "Izjava je spremljena.")


@router.post("/radni/ugovori/{ugovor_id}/izjave/{izjava_id}/obrisi")
def obrisi_izjavu(ugovor_id: int, izjava_id: int, request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    smije, poruka_prava = _smije_pisati(korisnik, "ugovori")
    if not smije:
        return _render(request, greska=poruka_prava, status_code=403)
    try:
        with db.connect() as conn:
            with db.transaction(conn):
                izjava = conn.execute(
                    "SELECT id, iznos FROM izjava WHERE id = ? AND ugovor_id = ?",
                    (izjava_id, ugovor_id),
                ).fetchone()
                if izjava is None:
                    raise HTTPException(404, "Izjava ne postoji.")
                _provjeri_izjavu(conn, ugovor_id, -float(izjava["iznos"]))
                conn.execute("DELETE FROM izjava WHERE id = ?", (izjava_id,))
                _audit(conn, "izjava", izjava_id, "brisanje", f"Ugovor #{ugovor_id}")
    except ValueError as exc:
        return _preusmjeravanje_ugovora(ugovor_id, greska=str(exc))
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    return _preusmjeravanje_ugovora(ugovor_id, "Izjava je obrisana.")


@router.post("/radni/ugovori/{ugovor_id}/dokumenti")
async def dodaj_dokument(
    ugovor_id: int, request: Request, datoteka: UploadFile = File(...)
):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    odgovor = _zabrana_dokumenata(request, korisnik)
    if odgovor is not None:
        return odgovor

    naziv = (datoteka.filename or "").strip()
    if not naziv.lower().endswith(".pdf"):
        return _render(request, greska="Moguće je učitati samo PDF dokumente.", status_code=400)
    sadrzaj = await datoteka.read(MAX_DOKUMENT_BAJTOVA + 1)
    if len(sadrzaj) > MAX_DOKUMENT_BAJTOVA:
        return _render(request, greska="PDF dokument je prevelik (maks. 20 MB).", status_code=400)
    if not sadrzaj.startswith(b"%PDF"):
        return _render(request, greska="Datoteka nije valjani PDF dokument.", status_code=400)

    try:
        with db.connect() as conn:
            ugovor = conn.execute(
                "SELECT id FROM ugovor WHERE id = ?", (ugovor_id,)
            ).fetchone()
        if ugovor is None:
            raise HTTPException(404, "Ugovor ne postoji.")

        direktorij = _uploads_root() / "ugovori" / str(ugovor_id)
        direktorij.mkdir(parents=True, exist_ok=True)
        ime = f"{secrets.token_hex(8)}_{_sigurno_ime_dokumenta(naziv)}"
        relativna_putanja = (Path("ugovori") / str(ugovor_id) / ime).as_posix()
        cilj = direktorij / ime
        cilj.write_bytes(sadrzaj)
        try:
            with db.connect() as conn:
                with db.transaction(conn):
                    cur = conn.execute(
                        """
                        INSERT INTO dokument
                            (ugovor_id, naziv, putanja, velicina, upload_at, korisnik_id)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ugovor_id,
                            naziv[:200],
                            relativna_putanja,
                            len(sadrzaj),
                            datetime.now().isoformat(timespec="seconds"),
                            korisnik["id"],
                        ),
                    )
                    _audit(
                        conn,
                        "dokument",
                        int(cur.lastrowid),
                        "upload",
                        naziv[:200],
                        korisnik["id"],
                    )
        except Exception:
            cilj.unlink(missing_ok=True)
            raise
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    return _preusmjeravanje("ugovori", "PDF dokument je spremljen.")


@router.get("/radni/dokumenti/{dokument_id}")
def otvori_dokument(dokument_id: int, request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    odgovor = _zabrana_dokumenata(request, korisnik)
    if odgovor is not None:
        return odgovor
    try:
        with db.connect() as conn:
            red = conn.execute(
                "SELECT naziv, putanja FROM dokument WHERE id = ?", (dokument_id,)
            ).fetchone()
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    if red is None:
        raise HTTPException(404, "Dokument ne postoji.")
    putanja = _putanja_dokumenta(red["putanja"])
    if not putanja.is_file():
        raise HTTPException(404, "Datoteka dokumenta ne postoji.")
    naziv = _sigurno_ime_dokumenta(red["naziv"])
    return Response(
        content=putanja.read_bytes(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{naziv}"'},
    )


@router.post("/radni/dokumenti/{dokument_id}/obrisi")
def obrisi_dokument(dokument_id: int, request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    odgovor = _zabrana_dokumenata(request, korisnik)
    if odgovor is not None:
        return odgovor
    try:
        with db.connect() as conn:
            with db.transaction(conn):
                red = conn.execute(
                    "SELECT putanja FROM dokument WHERE id = ?", (dokument_id,)
                ).fetchone()
                if red is None:
                    raise HTTPException(404, "Dokument ne postoji.")
                conn.execute("DELETE FROM dokument WHERE id = ?", (dokument_id,))
                _audit(
                    conn,
                    "dokument",
                    dokument_id,
                    "brisanje",
                    red["putanja"],
                    korisnik["id"],
                )
        _putanja_dokumenta(red["putanja"]).unlink(missing_ok=True)
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    return _preusmjeravanje("ugovori", "PDF dokument je obrisan.")


@router.post("/radni/dispozicije/{dispozicija_id}/zatvori")
async def zatvori_dispoziciju(dispozicija_id: int, request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    if korisnik["uloga"] != "sumarija":
        return _render(
            request,
            greska="Dispoziciju može zatvoriti samo matična šumarija.",
            status_code=403,
        )
    forma = await request.form()
    napomena = _tekst(forma, "napomena", "Napomena", False)
    try:
        with db.connect() as conn:
            with db.transaction(conn):
                red = conn.execute(
                    """
                    SELECT id, broj, kolicina, status, javna_nabava, sumarija_id
                    FROM dispozicija WHERE id = ?
                    """,
                    (dispozicija_id,),
                ).fetchone()
                if red is None:
                    raise HTTPException(404, "Dispozicija ne postoji.")
                if int(red["sumarija_id"] or 0) != int(korisnik["sumarija_id"] or 0):
                    return _render(
                        request,
                        greska="Ova dispozicija pripada drugoj šumariji.",
                        status_code=403,
                    )
                if red["javna_nabava"] == 1:
                    raise ValueError(
                        "JN dispozicija se zatvara automatski kada je otpremljena cijela količina."
                    )
                if red["status"] == "zatvorena":
                    raise ValueError("Dispozicija je već zatvorena.")
                kolicina = float(red["kolicina"])
                otpremljeno = float(
                    conn.execute(
                        """
                        SELECT COALESCE(SUM(kolicina), 0) AS kolicina FROM otprema
                        WHERE dispozicija_id = ? AND ponistena = 0
                        """,
                        (dispozicija_id,),
                    ).fetchone()["kolicina"]
                )
                if otpremljeno > kolicina + 1e-9:
                    raise ValueError(
                        "Otpremljeno je više od količine dispozicije; provjeri otpreme."
                    )
                povratak = max(0.0, kolicina - otpremljeno)
                opis = (
                    napomena
                    or f"Ručno zatvoreno; {povratak:.2f} m³ vraćeno ugovoru."
                )
                conn.execute(
                    """
                    UPDATE dispozicija
                    SET kolicina_eff = ?, povratak_ugovoru = ?, status = 'zatvorena',
                        closed_at = ?, zatvorena_po = ?, zatvorena_napomena = ?
                    WHERE id = ?
                    """,
                    (
                        otpremljeno,
                        povratak,
                        date.today().isoformat(),
                        korisnik["id"],
                        opis,
                        dispozicija_id,
                    ),
                )
                _audit(
                    conn,
                    "dispozicija",
                    dispozicija_id,
                    "zatvaranje",
                    (
                        f"Otpremljeno {otpremljeno:.2f} m³; "
                        f"ugovoru vraćeno {povratak:.2f} m³. {opis}"
                    ),
                    korisnik["id"],
                )
    except ValueError as exc:
        return _render(request, greska=str(exc), status_code=400)
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    return _preusmjeravanje(
        "dispozicije",
        f"Dispozicija je zatvorena; {povratak:.2f} m³ vraćeno ugovoru.",
    )


@router.post("/radni/dispozicije/{dispozicija_id}/vrati")
async def vrati_dispoziciju(dispozicija_id: int, request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    if korisnik["uloga"] not in {"admin", "komercijala", "voditelj"}:
        return _render(
            request,
            greska="Zatvorenu dispoziciju može ponovno otvoriti ADM, KOM ili VOD.",
            status_code=403,
        )
    forma = await request.form()
    razlog = _tekst(forma, "razlog", "Razlog", False)
    try:
        with db.connect() as conn:
            with db.transaction(conn):
                red = conn.execute(
                    """
                    SELECT id, broj, kolicina, kolicina_eff, povratak_ugovoru, status
                    FROM dispozicija WHERE id = ?
                    """,
                    (dispozicija_id,),
                ).fetchone()
                if red is None:
                    raise HTTPException(404, "Dispozicija ne postoji.")
                if red["status"] != "zatvorena":
                    raise ValueError("Dispozicija nije zatvorena.")
                if red["kolicina_eff"] is None:
                    conn.execute(
                        """
                        UPDATE dispozicija
                        SET status = 'otvorena', closed_at = NULL
                        WHERE id = ?
                        """,
                        (dispozicija_id,),
                    )
                    opis = "Ponovno otvorena automatski zatvorena dispozicija."
                else:
                    conn.execute(
                        """
                        UPDATE dispozicija
                        SET kolicina_eff = NULL, povratak_ugovoru = NULL,
                            status = 'otvorena', closed_at = NULL,
                            zatvorena_po = NULL, zatvorena_napomena = NULL
                        WHERE id = ?
                        """,
                        (dispozicija_id,),
                    )
                    opis = (
                        f"Ponovno otvorena trajno zatvorena dispozicija. "
                        f"Efektivna količina bila je {float(red['kolicina_eff']):.2f} m³, "
                        f"vraćeno ugovoru {float(red['povratak_ugovoru'] or 0):.2f} m³."
                    )
                _audit(
                    conn,
                    "dispozicija",
                    dispozicija_id,
                    "vracanje_u_otvorenu",
                    opis + (f" Razlog: {razlog}" if razlog else ""),
                    korisnik["id"],
                )
    except ValueError as exc:
        return _render(request, greska=str(exc), status_code=400)
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    return _preusmjeravanje("dispozicije", "Dispozicija je ponovno otvorena.")


async def _mutacija(request: Request, kljuc: str, zapis_id: int | None, brisanje: bool):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    config = KONFIG.get(kljuc)
    if config is None:
        raise HTTPException(404, "Nepoznati radni registar.")

    forma = None if brisanje else await request.form()
    podaci_greske = None if forma is None else {
        "kljuc": kljuc,
        "zapis_id": zapis_id,
        "vrijednosti": dict(forma),
    }
    upozorenje: str | None = None

    try:
        with db.connect() as conn:
            with db.transaction(conn):
                trenutni: dict[str, Any] | None = None
                if zapis_id is not None:
                    red = conn.execute(
                        f"SELECT * FROM {config['tablica']} WHERE id = ?", (zapis_id,)
                    ).fetchone()
                    if red is None:
                        raise HTTPException(404, "Zapis ne postoji.")
                    trenutni = dict(red)
                    if kljuc in OTPREMNI_ZAPISI:
                        dispozicija = conn.execute(
                            "SELECT sumarija_id, kolicina_eff FROM dispozicija WHERE id = ?",
                            (trenutni["dispozicija_id"],),
                        ).fetchone()
                        trenutni["sumarija_id"] = (
                            dispozicija["sumarija_id"] if dispozicija else None
                        )
                        if dispozicija is not None and dispozicija["kolicina_eff"] is not None:
                            raise ValueError(
                                "Dispozicija je trajno zatvorena; otprema se ne može mijenjati."
                            )
                    if kljuc == "dispozicije" and trenutni.get("kolicina_eff") is not None:
                        raise ValueError(
                            "Dispozicija je trajno zatvorena; može se samo ponovno otvoriti."
                        )

                smije, poruka_prava = _smije_pisati(korisnik, kljuc, trenutni)
                napomena_samo = False
                if (
                    not smije
                    and kljuc == "javno_nadmetanje"
                    and korisnik.get("uloga") == "sumarija"
                    and zapis_id is not None
                    and not brisanje
                    and trenutni is not None
                    and int(trenutni.get("sumarija_id") or 0) == int(korisnik.get("sumarija_id") or 0)
                ):
                    napomena_samo = True
                    smije = True
                if not smije:
                    raise ValueError(poruka_prava)

                if brisanje:
                    if kljuc == "blokade":
                        raise HTTPException(405, "STOP potvrda ne može se obrisati; odblokirajte kupca.")
                    conn.execute(
                        f"DELETE FROM {config['tablica']} WHERE id = ?", (zapis_id,)
                    )
                    _audit(conn, config["tablica"], zapis_id, "brisanje")
                    poruka = "Zapis je obrisan."
                    if kljuc in OTPREMNI_ZAPISI and trenutni is not None:
                        _azuriraj_status_dispozicije(conn, trenutni["dispozicija_id"])
                else:
                    sumarija_id = (
                        korisnik["sumarija_id"] if korisnik["uloga"] == "sumarija" else None
                    )
                    if napomena_samo:
                        vrijednosti = dict(trenutni)
                        for k in ("id","seed_key","created_by","created_at","closed_at"):
                            vrijednosti.pop(k, None)
                        vrijednosti["napomena"] = _tekst(forma, "napomena", "Napomena", False)
                        potvrda_ugovora = False
                        upozorenje = None
                    else:
                        vrijednosti = _parse_form(
                            conn, config, forma, trenutni, korisnik["id"], sumarija_id
                        )
                        potvrda_ugovora = (
                            kljuc == "dispozicije"
                            and forma is not None
                            and _checkbox(forma, "potvrda_ugovora") == 1
                        )
                        upozorenje = _validiraj(
                            conn, kljuc, vrijednosti, zapis_id, korisnik, potvrda_ugovora
                        )

                    if kljuc == "blokade":
                        _spremi_blokadu(conn, vrijednosti)
                        poruka = "STOP potvrda je spremljena; kupac je blokiran."
                    else:
                        stupci = list(vrijednosti)
                        placeholders = ", ".join(["?"] * len(stupci))
                        novi_id: int | None = None
                        if zapis_id is None:
                            cur = conn.execute(
                                f"INSERT INTO {config['tablica']} ({', '.join(stupci)}) "
                                f"VALUES ({placeholders})",
                                tuple(vrijednosti.values()),
                            )
                            novi_id = int(cur.lastrowid)
                            _audit(conn, config["tablica"], novi_id, "kreiranje")
                            poruka = "Zapis je spremljen."
                        else:
                            dodijele = ", ".join([f"{stupac} = ?" for stupac in stupci])
                            conn.execute(
                                f"UPDATE {config['tablica']} SET {dodijele} WHERE id = ?",
                                (*vrijednosti.values(), zapis_id),
                            )
                            _audit(conn, config["tablica"], zapis_id, "izmjena")
                            poruka = "Zapis je ažuriran."
                        if (
                            kljuc == "dispozicije"
                            and potvrda_ugovora
                            and vrijednosti.get("ugovor_id") is not None
                        ):
                            neuskladenost = _opis_neuskladenosti_ugovora(
                                conn, vrijednosti["ugovor_id"], vrijednosti
                            )
                            if neuskladenost:
                                _audit(
                                    conn,
                                    "dispozicija",
                                    zapis_id if zapis_id is not None else novi_id,
                                    "potvrda_neuskladenog_ugovora",
                                    f"Ugovor #{vrijednosti['ugovor_id']}: {neuskladenost}",
                                    korisnik["id"] if korisnik else None,
                                )
                        if kljuc in OTPREMNI_ZAPISI:
                            _azuriraj_status_dispozicije(conn, vrijednosti["dispozicija_id"])
                            if (
                                trenutni is not None
                                and trenutni["dispozicija_id"] != vrijednosti["dispozicija_id"]
                            ):
                                _azuriraj_status_dispozicije(conn, trenutni["dispozicija_id"])
                        if kljuc == "dispozicije" and zapis_id is not None:
                            if vrijednosti["status"] == "zatvorena" and trenutni["status"] != "zatvorena":
                                conn.execute(
                                    "UPDATE dispozicija SET closed_at = ? WHERE id = ?",
                                    (date.today().isoformat(), zapis_id),
                                )
                            elif vrijednosti["status"] == "otvorena":
                                conn.execute(
                                    "UPDATE dispozicija SET closed_at = NULL WHERE id = ?",
                                    (zapis_id,),
                                )
    except HTTPException:
        raise
    except GreskaForme as exc:
        if podaci_greske is not None:
            podaci_greske["greska_polje"] = exc.polje
        return templates.TemplateResponse(request=request, name='radni.html', context=build_context(request, greska=str(exc), uneseno=podaci_greske, sekcija=kljuc), status_code=400)
    except ValueError as exc:
        return templates.TemplateResponse(request=request, name='radni.html', context=build_context(request, greska=str(exc), uneseno=podaci_greske, sekcija=kljuc), status_code=400)
    except sqlite3.IntegrityError as exc:
        return _render(
            request, greska=_poruka_integriteta(exc), status_code=400, podaci=podaci_greske
        )
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc

    return _preusmjeravanje(kljuc, poruka, upozorenje)


@router.get("/radni")
def radni(request: Request):
    _provjeri_pokretanje(request)
    _, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    return _render(
        request,
        poruka=request.query_params.get("poruka"),
        greska=request.query_params.get("greska"),
        upozorenje=request.query_params.get("upozorenje"),
    )


@router.post("/radni/uvoz")
async def uvoz_excel(request: Request, datoteka: UploadFile = File(...)):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    smije, poruka_prava = _smije_pisati(korisnik, "ugovori")
    if not smije:
        return _render(request, greska=poruka_prava, status_code=403)
    naziv = datoteka.filename or "datoteka.xlsx"
    if not naziv.lower().endswith((".xlsx", ".xlsm")):
        return _render(request, greska="Odaberi Excel datoteku (.xlsx).", status_code=400)
    sadrzaj = await datoteka.read()
    try:
        rezultat = uvozi_kupce_i_ugovore(sadrzaj, naziv)
    except ValueError as exc:
        return _render(request, greska=str(exc), status_code=400)
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    return _preusmjeravanje("ugovori", rezultat["poruka"])




def _pdf_ugovori(redovi: list[dict[str, Any]], korisnik: dict[str, Any]) -> bytes:
    izlaz = BytesIO()
    velicina_stranice = landscape(A4)
    pdf = canvas.Canvas(izlaz, pagesize=velicina_stranice, pageCompression=0)
    sirina_stranice, visina_stranice = velicina_stranice
    margina = 30
    y = visina_stranice - margina
    font = "Vera"
    velicina = 8.5
    visina_zaglavlja = 20
    razmak_linija = 10
    stupci = [
        ("ID", 35, "left"),
        ("Kupac", 190, "left"),
        ("Vrsta", 90, "left"),
        ("Klasa", 55, "left"),
        ("Ugovoreno", 65, "right"),
        ("UGOVOR+IZJAVE", 75, "right"),
        ("Napisano disp.", 72, "right"),
        ("Za napisati disp.", 75, "right"),
        ("Za otpremiti", 70, "right"),
    ]
    ukupna_sirina = sum(s[1] for s in stupci)

    def zaglavlje_tablice() -> None:
        nonlocal y
        pdf.setFillColor(colors.HexColor("#e8edf3"))
        pdf.rect(margina, y - visina_zaglavlja, ukupna_sirina, visina_zaglavlja, fill=1, stroke=1)
        pdf.setFillColor(colors.black)
        pdf.setFont(font, velicina)
        x = margina
        for naziv, sirina, poravnanje in stupci:
            sirina_teksta = pdfmetrics.stringWidth(naziv, font, velicina)
            if poravnanje == "right":
                pdf.drawString(x + sirina - 4 - sirina_teksta, y - 13, naziv)
            else:
                pdf.drawString(x + 4, y - 13, naziv)
            x += sirina
        y -= visina_zaglavlja

    pdf.setTitle("Ispis ugovora")
    pdf.setFont("Helvetica", 11)
    pdf.drawString(margina, y, "Ispis ugovora")
    y -= 16
    pdf.setFillColor(colors.HexColor("#9b1c1c"))
    pdf.setFont("Helvetica", 8)
    pdf.drawString(margina, y, f"Ispis: {datetime.now().strftime('%d.%m.%Y. %H:%M:%S')} | Broj zapisa: {len(redovi)}")
    pdf.setFillColor(colors.black)
    y -= 14
    zaglavlje_tablice()

    for red in redovi:
        kupac_linije = _wrap_za_pdf(red.get("kupac") or "-", font, velicina, 184)
        vrsta_linije = _wrap_za_pdf(red.get("vrsta") or "-", font, velicina, 84)
        broj_linija = max(len(kupac_linije), len(vrsta_linije), 1)
        visina_retka = max(18, broj_linija * razmak_linija + 6)
        if y - visina_retka < margina:
            pdf.showPage()
            y = visina_stranice - margina
            zaglavlje_tablice()
        blokiran = bool(red.get("kupac_blokiran"))
        prag = float(red.get("ugovor_plus_izjave") or 0) * 0.1
        if blokiran:
            pdf.setFillColor(colors.HexColor("#ffe5e5"))
            pdf.rect(margina, y - visina_retka, ukupna_sirina, visina_retka, fill=1, stroke=0)
            pdf.setFillColor(colors.black)
        for idx in range(broj_linija):
            tekst_y = y - 12 - idx * razmak_linija
            x = margina
            vrijednosti = [
                (str(red.get("id") or "-"), 35, "left"),
                (kupac_linije[idx] if idx < len(kupac_linije) else "", 190, "left"),
                (vrsta_linije[idx] if idx < len(vrsta_linije) else "", 90, "left"),
                (str(red.get("klasa") or "-") if idx == 0 else "", 55, "left"),
                (_mjera_za_pdf(red.get("kolicina_ugovorena")) if idx == 0 else "", 65, "right"),
                (_mjera_za_pdf(red.get("ugovor_plus_izjave")) if idx == 0 else "", 75, "right"),
                (_mjera_za_pdf(red.get("napisano_dispozicija")) if idx == 0 else "", 72, "right"),
                (_mjera_za_pdf(red.get("za_napisati_disp")) if idx == 0 else "", 75, "right"),
                (_mjera_za_pdf(red.get("za_otpremiti")) if idx == 0 else "", 70, "right"),
            ]
            for i, (tekst, sirina, poravnanje) in enumerate(vrijednosti):
                if idx == 0 and i in (7, 8):
                    val = float(red.get("za_napisati_disp") or 0) if i == 7 else float(red.get("za_otpremiti") or 0)
                    if val < prag:
                        pdf.setFillColor(colors.HexColor("#ffd8a8"))
                        pdf.rect(x, y - visina_retka, sirina, visina_retka, fill=1, stroke=0)
                        pdf.setFillColor(colors.black)
                if tekst:
                    sirina_teksta = pdfmetrics.stringWidth(tekst, font, velicina)
                    if poravnanje == "right":
                        pdf.drawString(x + sirina - 4 - sirina_teksta, tekst_y, tekst)
                    else:
                        pdf.drawString(x + 4, tekst_y, tekst)
                x += sirina
        pdf.setStrokeColor(colors.HexColor("#ccd3dc"))
        pdf.rect(margina, y - visina_retka, ukupna_sirina, visina_retka, fill=0, stroke=1)
        pdf.setStrokeColor(colors.black)
        y -= visina_retka

    pdf.save()
    return izlaz.getvalue()


def _csv_celija(vrijednost: Any) -> str:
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


@router.get("/radni/izvoz")
def izvoz_csv(request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    try:
        kontekst = build_context(request, izvoz=True)
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    sekcija = request.query_params.get("sekcija", "")
    dopustene = {tab["kljuc"] for tab in kontekst["tabovi"]}
    if sekcija not in dopustene or sekcija not in kontekst["podaci"]:
        raise HTTPException(400, "Nepoznata sekcija za izvoz.")
    redovi = kontekst["podaci"][sekcija]
    izlaz = StringIO()
    pisac = csv.writer(izlaz, delimiter=";", lineterminator="\r\n")
    if redovi:
        stupci = list(redovi[0].keys())
        pisac.writerow(stupci)
        for red in redovi:
            pisac.writerow([_csv_celija(red.get(stupac)) for stupac in stupci])
    else:
        pisac.writerow(["Nema podataka za odabrane filtre."])
    sadrzaj = ("\ufeff" + izlaz.getvalue()).encode("utf-8")
    naziv = f"izvoz-{sekcija}-{date.today().isoformat()}.csv"
    return Response(
        content=sadrzaj,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{naziv}"'},
    )


@router.get("/radni/ugovori/ispis-pdf")
def ispis_ugovora_pdf(request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    if korisnik.get("uloga") not in {"admin", "komercijala", "voditelj"}:
        raise HTTPException(403, "Nemate pravo ispisa ugovora.")
    kontekst = build_context(request, sekcija="ugovori")
    redovi = kontekst["podaci"]["ugovori"]
    sadrzaj = _pdf_ugovori(redovi, korisnik)
    return Response(
        content=sadrzaj,
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="ugovori.pdf"'},
    )

@router.get("/radni/dispozicije/ispis-pdf")
def ispis_dispozicija_pdf(request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    try:
        redovi = _dispozicije_za_ispis(request, korisnik)
        sadrzaj = _pdf_dispozicije(redovi, korisnik)
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    naziv = f"dispozicije_{date.today().isoformat()}.pdf"
    return Response(
        content=sadrzaj,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{naziv}"'},
    )


@router.get("/radni/javno_nadmetanje/ispis-pdf")
def ispis_jn_dispozicija_pdf(request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    try:
        redovi = _jn_dispozicije_za_ispis(request, korisnik)
        sadrzaj = _pdf_dispozicije(redovi, korisnik, pokazi_jn=True)
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    naziv = f"jn_dispozicije_{date.today().isoformat()}.pdf"
    return Response(
        content=sadrzaj,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{naziv}"'},
    )


@router.post("/radni/{kljuc}/novo")
async def novi_radni_zapis(kljuc: str, request: Request):
    return await _mutacija(request, kljuc, None, False)


@router.post("/radni/{kljuc}/{zapis_id}/izmijeni")
async def izmijeni_radni_zapis(kljuc: str, zapis_id: int, request: Request):
    return await _mutacija(request, kljuc, zapis_id, False)


@router.post("/radni/{kljuc}/{zapis_id}/obrisi")
async def obrisi_radni_zapis(kljuc: str, zapis_id: int, request: Request):
    return await _mutacija(request, kljuc, zapis_id, True)


@router.post("/radni/blokade/{kupac_id}/odblokiraj")
def odblokiraj(kupac_id: int, request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    smije, poruka_prava = _smije_pisati(korisnik, "blokade")
    if not smije:
        return _render(request, greska=poruka_prava, status_code=403)
    with db.connect() as conn:
        with db.transaction(conn):
            red = conn.execute(
                "SELECT id FROM kupac WHERE id = ?", (kupac_id,)
            ).fetchone()
            if red is None:
                raise HTTPException(404, "Kupac ne postoji.")
            conn.execute(
                """
                UPDATE kupac
                SET blokiran = 0, blokada_razlog = NULL, blokada_od = NULL, blokada_do = NULL
                WHERE id = ?
                """,
                (kupac_id,),
            )
            _audit(conn, "kupac", kupac_id, "odblokiranje")
    return _preusmjeravanje("blokade", "Kupac je odblokiran.")
