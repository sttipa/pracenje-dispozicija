from __future__ import annotations

import logging
import mimetypes
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, db, metrike
from .audit import router as audit_router
from .dashboard import router as dashboard_router
from .logiranje import konfiguriraj_logiranje
from .prijava import router as prijava_router
from .radni_rute import router as radni_router
from .seed import seed_database

mimetypes.add_type("image/webp", ".webp")
konfiguriraj_logiranje()
logger = logging.getLogger("dispozicije")

templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))

TIP_OPCIJE = (
    {"value": "TR", "label": "TR — trupci"},
    {"value": "PR", "label": "PR — prostorno drvo"},
)

ULOGA_OPCIJE = (
    {"value": "admin", "label": "Admin"},
    {"value": "komercijala", "label": "Komercijala"},
    {"value": "voditelj", "label": "Voditelj"},
    {"value": "sumarija", "label": "Šumarija"},
)

TRUTHY = {"1", "on", "true", "yes", "da"}
FALSY = {"0", "off", "false", "no", "ne", ""}
FLAG_FIELDS = {"aktivan", "blokiran"}
DATUM_OBRAZAC = re.compile(r"\d{4}-\d{2}-\d{2}")

OPCIJSKI_IZVORI = {
    "sumarija_id": ("sumarija", "aktivan = 1", "kod, naziv"),
    "vrsta_id": ("vrsta", "aktivan = 1", "kod, naziv"),
    "klasa_id": ("klasa", "aktivan = 1", "kod, naziv"),
}


def polje(
    ime: str,
    natpis: str,
    tip: str = "text",
    obavezan: bool = True,
    izvornik: str | None = None,
    fiksne: tuple[dict[str, str], ...] | None = None,
    zadano: Any = None,
) -> dict[str, Any]:
    return {
        "ime": ime,
        "natpis": natpis,
        "tip": tip,
        "obavezan": obavezan,
        "izvornik": izvornik,
        "fiksne": fiksne,
        "zadano": zadano,
    }


REGISTRI: dict[str, dict[str, Any]] = {
    "sumarije": {
        "naziv": "Šumarije",
        "tablica": "sumarija",
        "redoslijed": "kod, naziv",
        "stupci": ["kod", "naziv", "aktivan"],
        "polja": [
            polje("kod", "Kod"),
            polje("naziv", "Naziv"),
            polje("aktivan", "Aktivan", "checkbox", False, zadano=1),
        ],
    },
    "vrste": {
        "naziv": "Vrste drveta",
        "tablica": "vrsta",
        "redoslijed": "kod, naziv",
        "stupci": ["kod", "naziv", "aktivan"],
        "polja": [
            polje("kod", "Kod"),
            polje("naziv", "Naziv"),
            polje("aktivan", "Aktivan", "checkbox", False, zadano=1),
        ],
    },
    "klase": {
        "naziv": "Klase drveta",
        "tablica": "klasa",
        "redoslijed": "kod, naziv",
        "stupci": ["kod", "naziv", "aktivan"],
        "polja": [
            polje("kod", "Kod"),
            polje("naziv", "Naziv"),
            polje("aktivan", "Aktivan", "checkbox", False, zadano=1),
        ],
    },
    "vrsta_klasa": {
        "naziv": "Vrsta i klasa",
        "tablica": "vrsta_klasa",
        "redoslijed": "vrsta_id, klasa_id, tip",
        "stupci": ["vrsta_id", "klasa_id", "tip", "aktivan"],
        "polja": [
            polje("vrsta_id", "Vrsta drveta", "select", izvornik="vrsta_id"),
            polje("klasa_id", "Klasa drveta", "select", izvornik="klasa_id"),
            polje("tip", "Tip", "select", fiksne=TIP_OPCIJE, zadano="TR"),
            polje("aktivan", "Aktivan", "checkbox", False, zadano=1),
        ],
    },
    "kupci": {
        "naziv": "Kupci",
        "tablica": "kupac",
        "redoslijed": "naziv, oib",
        "stupci": [
            "naziv", "oib", "napomena", "blokiran",
            "blokada_razlog", "blokada_od", "blokada_do",
        ],
        "polja": [
            polje("naziv", "Naziv"),
            polje("oib", "OIB", obavezan=False),
            polje("napomena", "Napomena", obavezan=False),
            polje("blokiran", "STOP — blokiran", "checkbox", False, zadano=0),
            polje("blokada_razlog", "Razlog blokade", obavezan=False),
            polje("blokada_od", "Blokada od", "date", False),
            polje("blokada_do", "Blokada do (opcionalno)", "date", False),
        ],
    },
    "korisnici": {
        "naziv": "Korisnici",
        "tablica": "korisnik",
        "redoslijed": "ime",
        "stupci": ["ime", "kod", "uloga", "sumarija_id", "aktivan"],
        "polja": [
            polje("ime", "Ime"),
            polje("kod", "Šifra za prijavu"),
            polje("pin", "Novi PIN (ostavi prazno zadrži)", "password", False),
            polje("uloga", "Uloga", "select", fiksne=ULOGA_OPCIJE, zadano="sumarija"),
            polje("sumarija_id", "Šumarija", "select", False, izvornik="sumarija_id"),
            polje("aktivan", "Aktivan", "checkbox", False, zadano=1),
        ],
    },
}

NATPISI = {
    ime: polje_def["natpis"]
    for config in REGISTRI.values()
    for polje_def in config["polja"]
    for ime in [polje_def["ime"]]
}


@asynccontextmanager
async def lifespan(aplikacija: FastAPI):
    try:
        seed_database()
        aplikacija.state.db_greska = None
    except sqlite3.OperationalError as exc:
        status = 503 if db.is_lock_error(exc) else 500
        aplikacija.state.db_greska = (status, str(exc))
    yield


app = FastAPI(title="Dispozicije", lifespan=lifespan)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).with_name("static"))),
    name="static",
)


@app.middleware("http")
async def csrf_kolacic(request: Request, pozovi):
    if request.url.path.startswith("/static"):
        return await pozovi(request)
    token = auth.csrf_token(request)
    odgovor = await pozovi(request)
    if auth.CSRF_COOKIE not in request.cookies:
        auth.postavi_csrf(odgovor, token)
    return odgovor


@app.middleware("http")
async def zapisuj_zahtjeve(request: Request, pozovi):
    request_id = request.headers.get("x-request-id") or secrets.token_hex(8)
    request.state.request_id = request_id
    pocetak = time.perf_counter()
    status = 500
    try:
        odgovor = await pozovi(request)
        status = odgovor.status_code
        return odgovor
    finally:
        trajanje = time.perf_counter() - pocetak
        metrike.zabiljezi(status, trajanje)
        logger.info(
            "http_zahtjev",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": status,
                "ms": round(trajanje * 1000, 2),
            },
        )
        if "odgovor" in locals():
            odgovor.headers["X-Request-ID"] = request_id


app.include_router(prijava_router, dependencies=[Depends(auth.provjeri_csrf)])
app.include_router(radni_router, dependencies=[Depends(auth.provjeri_csrf)])
app.include_router(audit_router, dependencies=[Depends(auth.provjeri_csrf)])
app.include_router(dashboard_router, dependencies=[Depends(auth.provjeri_csrf)])


def _provjeri_pokretanje() -> None:
    greska = getattr(app.state, "db_greska", None)
    if greska is None:
        return
    status, _ = greska
    if status == 503:
        raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.")
    raise HTTPException(500, "Baza nije ispravno inicijalizirana.")


def _opcijska_etiketa(red: dict[str, Any]) -> str:
    kod = red.get("kod")
    naziv = red.get("naziv")
    if kod and naziv:
        return f"{kod} — {naziv}"
    return str(kod or naziv or red.get("id", ""))


def _opcije(conn: sqlite3.Connection, polje_def: dict[str, Any], trenutno: Any) -> list[dict[str, Any]]:
    if polje_def["fiksne"] is not None:
        return [
            {
                "value": opcija["value"],
                "label": opcija["label"],
                "selected": str(trenutno) == opcija["value"],
            }
            for opcija in polje_def["fiksne"]
        ]

    tablica, uvjet, redoslijed = OPCIJSKI_IZVORI[polje_def["izvornik"]]
    id_trenutnog = trenutno if isinstance(trenutno, int) else -1
    redovi = conn.execute(
        f"SELECT * FROM {tablica} WHERE ({uvjet}) OR id = ? ORDER BY {redoslijed}",
        (id_trenutnog,),
    ).fetchall()
    return [
        {
            "value": str(red["id"]),
            "label": _opcijska_etiketa(dict(red)),
            "selected": trenutno is not None and red["id"] == trenutno,
        }
        for red in redovi
    ]


def _dopustene_vrijednosti(
    conn: sqlite3.Connection, polje_def: dict[str, Any], trenutno: Any
) -> set[str]:
    if polje_def["fiksne"] is not None:
        return {opcija["value"] for opcija in polje_def["fiksne"]}
    tablica, uvjet, _ = OPCIJSKI_IZVORI[polje_def["izvornik"]]
    id_trenutnog = trenutno if isinstance(trenutno, int) else -1
    redovi = conn.execute(
        f"SELECT id FROM {tablica} WHERE ({uvjet}) OR id = ?", (id_trenutnog,)
    ).fetchall()
    return {str(red["id"]) for red in redovi}


def parse_form(
    config: dict[str, Any],
    forma: Any,
    conn: sqlite3.Connection,
    trenutni: dict[str, Any] | None = None,
) -> dict[str, Any]:
    trenutni = trenutni or {}
    vrijednosti: dict[str, Any] = {}

    for polje_def in config["polja"]:
        ime = polje_def["ime"]
        natpis = polje_def["natpis"]
        sirovo = forma.get(ime)

        if polje_def["tip"] == "checkbox":
            if sirovo is None:
                vrijednosti[ime] = 0
                continue
            if not isinstance(sirovo, str):
                raise ValueError(f"{natpis} mora imati ispravnu vrijednost.")
            normalizirano = sirovo.strip().lower()
            if normalizirano in TRUTHY:
                vrijednosti[ime] = 1
            elif normalizirano in FALSY:
                vrijednosti[ime] = 0
            else:
                raise ValueError(f"{natpis} ima nepoznatu vrijednost.")
            continue

        if sirovo is None:
            if polje_def["obavezan"]:
                raise ValueError(f"{natpis} je obavezan.")
            vrijednosti[ime] = None
            continue
        if not isinstance(sirovo, str):
            raise ValueError(f"{natpis} mora biti tekstno polje.")

        tekst = sirovo.strip()

        if polje_def["tip"] == "select":
            if not tekst:
                if polje_def["obavezan"]:
                    raise ValueError(f"{natpis} je obavezan.")
                vrijednosti[ime] = None
                continue
            dopusteno = _dopustene_vrijednosti(conn, polje_def, trenutni.get(ime))
            if tekst not in dopusteno:
                raise ValueError(f"Odabrani {natpis.lower()} nije dostupan.")
            vrijednosti[ime] = tekst if polje_def["fiksne"] is not None else int(tekst)
            continue

        if polje_def["tip"] == "date":
            if not tekst:
                if polje_def["obavezan"]:
                    raise ValueError(f"{natpis} je obavezan.")
                vrijednosti[ime] = None
                continue
            if not DATUM_OBRAZAC.fullmatch(tekst):
                raise ValueError(f"{natpis} mora biti datum u obliku GGGG-MM-DD.")
            try:
                date.fromisoformat(tekst)
            except ValueError as exc:
                raise ValueError(f"{natpis} nije stvarni datum.") from exc
            vrijednosti[ime] = tekst
            continue

        if not tekst and polje_def["obavezan"]:
            raise ValueError(f"{natpis} je obavezan.")
        vrijednosti[ime] = tekst or None

    if config["tablica"] == "korisnik":
        if vrijednosti.get("kod"):
            vrijednosti["kod"] = vrijednosti["kod"].strip().upper()
        pin = vrijednosti.pop("pin", None)
        if pin:
            if not pin.isdigit() or len(pin) < 4:
                raise ValueError("PIN mora imati barem 4 znamenke.")
            vrijednosti["pin_hash"] = auth.hash_pin(pin)
        uloga = vrijednosti["uloga"]
        sumarija_id = vrijednosti.get("sumarija_id")
        if uloga == "sumarija" and sumarija_id is None:
            raise ValueError("Korisnik s ulogom šumarije mora imati šumariju.")
        if uloga != "sumarija" and sumarija_id is not None:
            raise ValueError(f"Korisnik s ulogom {uloga} ne smije imati šumariju.")

    if config["tablica"] == "kupac":
        if vrijednosti["blokiran"] == 1:
            if not vrijednosti.get("blokada_razlog"):
                raise ValueError("Razlog blokade je obavezan.")
            if vrijednosti.get("blokada_od") is None:
                raise ValueError("Blokada mora imati datum od.")
            if (
                vrijednosti.get("blokada_do") is not None
                and vrijednosti["blokada_do"] < vrijednosti["blokada_od"]
            ):
                raise ValueError("Datum do mora biti nakon datuma od.")
        else:
            vrijednosti["blokada_razlog"] = None
            vrijednosti["blokada_od"] = None
            vrijednosti["blokada_do"] = None

    return vrijednosti


def _prikaz_reda(config: dict[str, Any], red: dict[str, Any]) -> str:
    tablica = config["tablica"]
    if tablica in {"sumarija", "vrsta", "klasa"}:
        return f"{red['kod']} — {red['naziv']}"
    if tablica == "vrsta_klasa":
        vrsta = db.fetch_one("SELECT kod FROM vrsta WHERE id = ?", (red["vrsta_id"],))
        klasa = db.fetch_one("SELECT kod FROM klasa WHERE id = ?", (red["klasa_id"],))
        return f"{vrsta['kod'] if vrsta else '?'} / {klasa['kod'] if klasa else '?'} / {red['tip']}"
    if tablica == "kupac":
        return red["oib"] and f"{red['naziv']} ({red['oib']})" or red["naziv"]
    return f"{red['ime']} ({red['uloga']})"


def _vrijednost_za_prikaz(ime: str, vrijednost: Any) -> str:
    if ime in FLAG_FIELDS:
        return "Da" if vrijednost else "Ne"
    if ime == "sumarija_id" and vrijednost is not None:
        red = db.fetch_one("SELECT kod, naziv FROM sumarija WHERE id = ?", (vrijednost,))
        if red:
            return f"{red['kod']} — {red['naziv']}"
    return "" if vrijednost is None else str(vrijednost)


def _obrazac(
    conn: sqlite3.Connection, config: dict[str, Any], kljuc: str, red: dict[str, Any] | None
) -> dict[str, Any]:
    zapis_id = red["id"] if red else None
    obrazac_id = f"obrazak-{kljuc}-{zapis_id if zapis_id is not None else 'novi'}"
    polja: list[dict[str, Any]] = []

    for polje_def in config["polja"]:
        ime = polje_def["ime"]
        trenutno = red.get(ime, polje_def["zadano"]) if red else polje_def["zadano"]
        unos: dict[str, Any] = {
            "ime": ime,
            "natpis": polje_def["natpis"],
            "tip": polje_def["tip"],
            "obavezan": polje_def["obavezan"],
        }
        if polje_def["tip"] == "checkbox":
            unos["checked"] = bool(trenutno)
        elif polje_def["tip"] == "select":
            unos["opcije"] = _opcije(conn, polje_def, trenutno)
        else:
            unos["vrijednost"] = "" if trenutno is None else str(trenutno)
        polja.append(unos)

    return {
        "id": obrazac_id,
        "zapis_id": zapis_id,
        "akcija": f"/registri/{kljuc}/novo" if red is None else f"/registri/{kljuc}/{zapis_id}/izmijeni",
        "akcija_brisanja": (
            None if red is None else f"/registri/{kljuc}/{zapis_id}/obrisi"
        ),
        "gumb": "Dodaj zapis" if red is None else "Spremi izmjene",
        "polja": polja,
    }


def _primijeni_unesene_vrijednosti(obrazac: dict[str, Any], vrijednosti: dict[str, Any]) -> None:
    for polje_def in obrazac["polja"]:
        ime = polje_def["ime"]
        if polje_def["tip"] == "checkbox":
            polje_def["checked"] = ime in vrijednosti
            continue
        sirovo = vrijednosti.get(ime)
        if not isinstance(sirovo, str):
            continue
        if polje_def["tip"] == "select":
            for opcija in polje_def["opcije"]:
                opcija["selected"] = opcija["value"] == sirovo
        else:
            polje_def["vrijednost"] = sirovo


def build_context(
    request: Request,
    poruka: str | None = None,
    greska: str | None = None,
    uneseno: dict[str, Any] | None = None,
) -> dict[str, Any]:
    brojevi: dict[str, int] = {}
    podaci: dict[str, list[dict[str, Any]]] = {}
    obrasci: dict[str, dict[str, Any]] = {}

    with db.connect() as conn:
        for kljuc, config in REGISTRI.items():
            redovi = [
                dict(red)
                for red in conn.execute(
                    f"SELECT * FROM {config['tablica']} ORDER BY {config['redoslijed']}"
                ).fetchall()
            ]
            for red in redovi:
                red["_prikaz"] = _prikaz_reda(config, red)
                red["_vrijednosti"] = [
                    {
                        "natpis": NATPISI.get(stupac, stupac),
                        "vrijednost": _vrijednost_za_prikaz(stupac, red.get(stupac)),
                    }
                    for stupac in config["stupci"]
                ]
            podaci[kljuc] = redovi
            brojevi[kljuc] = len(redovi)
            obrasci[kljuc] = {
                "novi": _obrazac(conn, config, kljuc, None),
                "postojeci": [_obrazac(conn, config, kljuc, red) for red in redovi],
            }

    if uneseno:
        kljuc = uneseno["kljuc"]
        zapis_id = uneseno["zapis_id"]
        obrazac = obrasci[kljuc]["novi"] if zapis_id is None else next(
            (
                obrazac
                for obrazac in obrasci[kljuc]["postojeci"]
                if obrazac["zapis_id"] == zapis_id
            ),
            None,
        )
        if obrazac is not None:
            _primijeni_unesene_vrijednosti(obrazac, uneseno["vrijednosti"])

    return {
        "request": request,
        "registri": [
            {
                "kljuc": kljuc,
                "naziv": config["naziv"],
                "stupci": [NATPISI.get(stupac, stupac) for stupac in config["stupci"]],
            }
            for kljuc, config in REGISTRI.items()
        ],
        "podaci": podaci,
        "brojevi": brojevi,
        "obrasci": obrasci,
        "poruka": poruka,
        "greska": greska,
    }


def _render(
    request: Request,
    poruka: str | None = None,
    greska: str | None = None,
    status_code: int = 200,
    podaci: dict[str, Any] | None = None,
):
    return templates.TemplateResponse(
        request=request,
        name="registri.html",
        context=build_context(request, poruka, greska, podaci),
        status_code=status_code,
    )


def _preusmjeravanje(kljuc: str, poruka: str):
    upit = urlencode({"poruka": poruka})
    return RedirectResponse(url=f"/registri?{upit}#reg-{kljuc}", status_code=303)


def _poruka_integriteta(exc: sqlite3.IntegrityError) -> str:
    tekst = str(exc)
    if "ux_sumarija_kod" in tekst or "sumarija.kod" in tekst:
        return "Šumarija s tim kodom već postoji."
    if "ux_vrsta_kod" in tekst or "ux_klasa_kod" in tekst or "vrsta.kod" in tekst or "klasa.kod" in tekst:
        return "Šifra već postoji."
    if "ux_kupac_oib" in tekst or "kupac.oib" in tekst:
        return "Kupac s tim OIB-om već postoji."
    if "ux_vrsta_klasa_kombinacija" in tekst or "vrsta_klasa" in tekst:
        return "Ta kombinacija vrste, klase i tipa već postoji."
    if "FOREIGN KEY" in tekst:
        return "Odabrana povezana vrijednost ne postoji ili nije dostupna."
    if "CHECK" in tekst:
        return "Jedno ili više polja ima neispravnu vrijednost."
    return "Zapis nije spremljen zbog integriteta podataka."


def _samo_admin(request: Request) -> RedirectResponse | None:
    korisnik = auth.trenutni_korisnik(request)
    if korisnik is None:
        return RedirectResponse("/prijava", status_code=303)
    if korisnik["uloga"] != "admin":
        raise HTTPException(403, "Registre uređuje samo administrator.")
    return None


async def _mutacija(request: Request, kljuc: str, zapis_id: int | None, brisanje: bool):
    _provjeri_pokretanje()
    odgovor = _samo_admin(request)
    if odgovor is not None:
        return odgovor
    config = REGISTRI.get(kljuc)
    if config is None:
        raise HTTPException(404, "Nepoznati registar.")

    forma = None if brisanje else await request.form()
    tablica = config["tablica"]
    podaci_greske = None if forma is None else {
        "kljuc": kljuc,
        "zapis_id": zapis_id,
        "vrijednosti": dict(forma),
    }

    try:
        with db.connect() as conn:
            with db.transaction(conn):
                trenutni: dict[str, Any] | None = None
                if zapis_id is not None:
                    red = conn.execute(
                        f"SELECT * FROM {tablica} WHERE id = ?", (zapis_id,)
                    ).fetchone()
                    if red is None:
                        raise HTTPException(404, "Zapis ne postoji.")
                    trenutni = dict(red)

                if brisanje:
                    cursor = conn.execute(
                        f"DELETE FROM {tablica} WHERE id = ?", (zapis_id,)
                    )
                    if cursor.rowcount == 0:
                        raise HTTPException(404, "Zapis ne postoji.")
                    poruka = "Zapis je obrisan."
                else:
                    vrijednosti = parse_form(config, forma, conn, trenutni)
                    stupci = list(vrijednosti)
                    placeholders = ", ".join(["?"] * len(stupci))
                    if zapis_id is None:
                        conn.execute(
                            f"INSERT INTO {tablica} ({', '.join(stupci)}) VALUES ({placeholders})",
                            tuple(vrijednosti.values()),
                        )
                        poruka = "Zapis je spremljen."
                    else:
                        dodijele = ", ".join([f"{stupac} = ?" for stupac in stupci])
                        cursor = conn.execute(
                            f"UPDATE {tablica} SET {dodijele} WHERE id = ?",
                            (*vrijednosti.values(), zapis_id),
                        )
                        if cursor.rowcount == 0:
                            raise HTTPException(404, "Zapis ne postoji.")
                        poruka = "Zapis je ažuriran."
    except HTTPException:
        raise
    except ValueError as exc:
        return _render(request, greska=str(exc), status_code=400, podaci=podaci_greske)
    except sqlite3.IntegrityError as exc:
        poruka_greske = (
            "Zapis je povezan s drugim zapisima i ne može se obrisati."
            if brisanje
            else _poruka_integriteta(exc)
        )
        return _render(request, greska=poruka_greske, status_code=400, podaci=podaci_greske)
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc

    return _preusmjeravanje(kljuc, poruka)


@app.get("/health")
def health() -> dict[str, str]:
    _provjeri_pokretanje()
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1").fetchone()
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Baza nije dostupna.") from exc
    return {"status": "ok"}


@app.get("/metrics")
def metrics() -> Response:
    return Response(
        metrike.prometheus(), media_type="text/plain; version=0.0.4; charset=utf-8"
    )


@app.get("/registri")
def registri(request: Request):
    _provjeri_pokretanje()
    odgovor = _samo_admin(request)
    if odgovor is not None:
        return odgovor
    return _render(
        request,
        poruka=request.query_params.get("poruka"),
        greska=request.query_params.get("greska"),
    )


@app.post("/registri/{kljuc}/novo", dependencies=[Depends(auth.provjeri_csrf)])
async def novi_zapis(kljuc: str, request: Request):
    return await _mutacija(request, kljuc, None, False)


@app.post(
    "/registri/{kljuc}/{zapis_id}/izmijeni", dependencies=[Depends(auth.provjeri_csrf)]
)
async def izmijeni_zapis(kljuc: str, zapis_id: int, request: Request):
    return await _mutacija(request, kljuc, zapis_id, False)


@app.post(
    "/registri/{kljuc}/{zapis_id}/obrisi", dependencies=[Depends(auth.provjeri_csrf)]
)
async def obrisi_zapis(kljuc: str, zapis_id: int, request: Request):
    return await _mutacija(request, kljuc, zapis_id, True)
