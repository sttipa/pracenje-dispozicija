from __future__ import annotations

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
from .validacija import checkbox as _checkbox
from .zapisi import GreskaForme
from .zapisi import audit as _audit
from .zapisi import azuriraj_status_dispozicije as _azuriraj_status_dispozicije
from .zapisi import opis_neuskladenosti_ugovora as _opis_neuskladenosti_ugovora
from .zapisi import parse_form as _parse_form
from .zapisi import poruka_integriteta as _poruka_integriteta
from .zapisi import postoji_vrsta_klasa as _postoji_vrsta_klasa
from .zapisi import provjeri_izjavu as _provjeri_izjavu
from .zapisi import spremi_blokadu as _spremi_blokadu
from .zapisi import validiraj as _validiraj
from .validacija import broj as _broj
from .validacija import datum as _datum
from .validacija import iznos as _iznos
from .validacija import tekst as _tekst

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))

def _zabrana_dokumenata(request: Request, korisnik: dict[str, Any]):
    smije, poruka = _smije_pisati(korisnik, "ugovori")
    if not smije:
        return _render(request, greska=poruka, status_code=403)
    return None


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


def _auto_broj_popratnice(
    conn: sqlite3.Connection, sumarija_id: int, datum: str, zapis_id: int | None = None
) -> str:
    suffix = datetime.strptime(datum, "%Y-%m-%d").strftime("%d%m%Y")
    redovi = conn.execute(
        "SELECT broj_popratnice FROM otprema "
        "WHERE sumarija_id = ? AND upper(trim(broj_popratnice)) LIKE ?",
        (sumarija_id, f"%/{suffix}"),
    ).fetchall()
    najveci = 0
    for red in redovi:
        broj = (red["broj_popratnice"] or "").strip()
        redni = broj.split("/", 1)[0]
        if redni.isdigit():
            najveci = max(najveci, int(redni))
    redni = najveci + 1
    while conn.execute(
        "SELECT 1 FROM otprema "
        "WHERE sumarija_id = ? AND upper(trim(broj_popratnice)) = ? "
        "AND (? IS NULL OR id != ?)",
        (sumarija_id, f"{redni}/{suffix}", zapis_id, zapis_id),
    ).fetchone():
        redni += 1
    return f"{redni}/{suffix}"


def _preusmjeravanje(kljuc: str, poruka: str, upozorenje: str | None = None):
    parametri: dict[str, str] = {"poruka": poruka}
    if upozorenje:
        parametri["upozorenje"] = upozorenje
    upit = urlencode(parametri)
    return RedirectResponse(url=f"/radni?{upit}#rad-{kljuc}", status_code=303)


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


def _izjava_greska(
    request: Request,
    ugovor_id: int,
    vrijednosti: dict[str, Any],
    poruka: str,
    polje: str | None = None,
):
    return templates.TemplateResponse(
        request=request,
        name="radni.html",
        context=build_context(
            request,
            greska=poruka,
            izjava_uneseno={
                "ugovor_id": ugovor_id,
                "vrijednosti": vrijednosti,
                "greska": poruka,
                "greska_polje": polje,
            },
            sekcija="ugovori",
        ),
        status_code=400,
    )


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
    vrijednosti_izjave = dict(forma)
    try:
        iznos = _iznos(forma, "iznos", "Iznos izjave (m³)")
        datum = _datum(forma, "datum", "Datum izjave", False) or date.today().isoformat()
        vrijednosti_izjave["datum"] = datum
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
        return _izjava_greska(request, ugovor_id, vrijednosti_izjave, str(exc))
    except sqlite3.IntegrityError as exc:
        return _izjava_greska(
            request, ugovor_id, vrijednosti_izjave, _poruka_integriteta(exc)
        )
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc
    return _preusmjeravanje_ugovora(ugovor_id, "Izjava je spremljena.")


def _novi_kupac_greska(
    request: Request, vrijednosti: dict[str, Any], poruka: str
):
    return templates.TemplateResponse(
        request=request,
        name="radni.html",
        context=build_context(
            request,
            greska=poruka,
            novi_kupac_uneseno={
                "vrijednosti": vrijednosti,
                "greska": poruka,
            },
            sekcija="ugovori",
        ),
        status_code=400,
    )


@router.post("/radni/ugovori/novi-kupac-izjava")
async def novi_kupac_izjava(request: Request):
    _provjeri_pokretanje(request)
    korisnik, odgovor = _trazena_prijava(request)
    if odgovor is not None:
        return odgovor
    smije, poruka_prava = _smije_pisati(korisnik, "ugovori")
    if not smije:
        return _render(request, greska=poruka_prava, status_code=403)

    forma = await request.form()
    vrijednosti = dict(forma)
    try:
        naziv = _tekst(forma, "naziv", "Naziv kupca")
        oib = _tekst(forma, "oib", "OIB", False)
        kupac_napomena = _tekst(forma, "kupac_napomena", "Napomena kupca", False)
        godina = _broj(forma, "godina", "Godina", cijeli=True)
        try:
            vrsta_id = int(forma.get("vrsta_id", ""))
            klasa_id = int(forma.get("klasa_id", ""))
        except (TypeError, ValueError) as exc:
            raise ValueError("Vrsta i klasa su obavezne.") from exc
        tip = _tekst(forma, "tip", "Tip")
        iznos = _iznos(forma, "iznos", "Iznos izjave (m³)")
        if iznos <= 0:
            raise ValueError("Iznos izjave mora biti pozitivan.")
        datum = _datum(forma, "datum", "Datum izjave")
        napomena = _tekst(forma, "napomena", "Napomena izjave", False)

        with db.connect() as conn:
            with db.transaction(conn):
                if not _postoji_vrsta_klasa(conn, vrsta_id, klasa_id, tip):
                    raise ValueError("Odabrana vrsta, klasa i tip nisu dostupni.")
                if oib:
                    postoji = conn.execute(
                        "SELECT 1 FROM kupac WHERE upper(trim(oib)) = upper(trim(?))",
                        (oib,),
                    ).fetchone()
                    if postoji is not None:
                        raise ValueError(
                            "Kupac s tim OIB-om već postoji; odaberi ga u registru kupaca."
                        )
                cur_kupac = conn.execute(
                    "INSERT INTO kupac (naziv, oib, napomena, blokiran) "
                    "VALUES (?, ?, ?, 0)",
                    (naziv, oib, kupac_napomena),
                )
                kupac_id = int(cur_kupac.lastrowid)
                cur_ugovor = conn.execute(
                    "INSERT INTO ugovor ("
                    "godina, kupac_id, vrsta_id, klasa_id, tip, "
                    "kolicina_ugovorena, napomena"
                    ") VALUES (?, ?, ?, ?, ?, 0, ?)",
                    (godina, kupac_id, vrsta_id, klasa_id, tip, None),
                )
                ugovor_id = int(cur_ugovor.lastrowid)
                cur_izjava = conn.execute(
                    "INSERT INTO izjava ("
                    "ugovor_id, iznos, datum, napomena, created_by, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        ugovor_id,
                        iznos,
                        datum,
                        napomena,
                        korisnik["id"],
                        date.today().isoformat(),
                    ),
                )
                _audit(
                    conn,
                    "kupac",
                    kupac_id,
                    "kreiranje",
                    "Novi kupac s prijenosom izjavom.",
                    korisnik["id"],
                )
                _audit(
                    conn,
                    "ugovor",
                    ugovor_id,
                    "kreiranje",
                    "Osnovica 0; prijenos je unesen izjavom.",
                    korisnik["id"],
                )
                _audit(
                    conn,
                    "izjava",
                    int(cur_izjava.lastrowid),
                    "kreiranje",
                    f"Ugovor #{ugovor_id}",
                    korisnik["id"],
                )
    except ValueError as exc:
        return _novi_kupac_greska(request, vrijednosti, str(exc))
    except sqlite3.IntegrityError as exc:
        return _novi_kupac_greska(request, vrijednosti, _poruka_integriteta(exc))
    except sqlite3.OperationalError as exc:
        if db.is_lock_error(exc):
            raise HTTPException(503, "Baza je zauzeta. Pokušajte ponovno.") from exc
        raise HTTPException(500, "Greška baze podataka.") from exc

    return _preusmjeravanje_ugovora(
        ugovor_id, "Kupac i izjava su spremljeni; ugovor ima osnovicu 0."
    )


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
                        if kljuc in OTPREMNI_ZAPISI:
                            dispozicija = conn.execute(
                                "SELECT sumarija_id FROM dispozicija WHERE id = ?",
                                (vrijednosti["dispozicija_id"],),
                            ).fetchone()
                            if dispozicija is None:
                                raise ValueError("Odabrana dispozicija ne postoji.")
                            vrijednosti["sumarija_id"] = dispozicija["sumarija_id"]
                            if not vrijednosti.get("broj_popratnice"):
                                vrijednosti["broj_popratnice"] = _auto_broj_popratnice(
                                    conn,
                                    dispozicija["sumarija_id"],
                                    vrijednosti["datum"],
                                    zapis_id,
                                )
                            else:
                                duplikat = conn.execute(
                                    "SELECT 1 FROM otprema "
                                    "WHERE sumarija_id = ? "
                                    "AND upper(trim(broj_popratnice)) = upper(trim(?)) "
                                    "AND (? IS NULL OR id != ?)",
                                    (
                                        dispozicija["sumarija_id"],
                                        vrijednosti["broj_popratnice"],
                                        zapis_id,
                                        zapis_id,
                                    ),
                                ).fetchone()
                                if duplikat is not None:
                                    raise GreskaForme(
                                        "Broj popratnice već postoji u ovoj šumariji.",
                                        "broj_popratnice",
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
        return _render(
            request,
            greska=str(exc),
            status_code=400,
            podaci=podaci_greske,
        )
    except ValueError as exc:
        return _render(
            request,
            greska=str(exc),
            status_code=400,
            podaci=podaci_greske,
        )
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
