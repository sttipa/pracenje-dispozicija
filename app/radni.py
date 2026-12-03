from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from . import auth, db
from .dokumenti import MAX_DOKUMENT_BAJTOVA
from .dokumenti import putanja_dokumenta as _putanja_dokumenta
from .dokumenti import sigurno_ime_dokumenta as _sigurno_ime_dokumenta
from .dokumenti import uploads_root as _uploads_root
from .izvoz import izvezi_csv
from .kontekst import build_context
from .kontekst import jn_rok_prekoracen as _jn_rok_prekoracen
from .konfiguracija import (
    IZJAVE_SUM,
    IZVORI,
    JN_ROK_DANA,
    KOLICINA_D,
    KONFIG,
    ODABIR_D,
    OTPREMNI_ZAPISI,
    PREOSTALO_D,
)
from .pdf import pdf_dispozicije as _pdf_dispozicije
from .pdf import pdf_ugovori as _pdf_ugovori
from .pdf import wrap_za_pdf as _wrap_za_pdf
from .pristup import provjeri_pokretanje as _provjeri_pokretanje
from .pristup import smije_pisati as _smije_pisati
from .pristup import trazena_prijava as _trazena_prijava
from .upiti import dispozicije_filteri as _dispozicije_filteri
from .upiti import jn_dispozicije_filteri as _jn_dispozicije_filteri
from .upiti import redoslijed as _redoslijed
from .upiti import uvjet_like as _uvjet_like
from .upiti import uvjeti_dispozicije as _uvjeti_dispozicije
from .uvoz import uvozi_kupce_i_ugovore
from .validacija import broj as _broj
from .validacija import checkbox as _checkbox
from .validacija import datum as _datum
from .validacija import iznos as _iznos
from .validacija import tekst as _tekst

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))

class GreskaForme(ValueError):
    def __init__(self, poruka: str, polje: str | None = None):
        super().__init__(poruka)
        self.polje = polje


def _zabrana_dokumenata(request: Request, korisnik: dict[str, Any]):
    smije, poruka = _smije_pisati(korisnik, "ugovori")
    if not smije:
        return _render(request, greska=poruka, status_code=403)
    return None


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
    sadrzaj = izvezi_csv(kontekst["podaci"][sekcija])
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
