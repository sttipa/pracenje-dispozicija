from __future__ import annotations

import math
import sqlite3
from datetime import date
from typing import Any
from urllib.parse import urlencode

from fastapi import Request

from . import auth, db
from .konfiguracija import (
    BROJ_D,
    BROJ_O,
    IZJAVE_SUM,
    IZVORI,
    JN_ROK_DANA,
    KOLICINA_D,
    KONFIG,
    ODABIR_D,
    ODABIR_O,
    OTPREMNI_ZAPISI,
    PLACENO_OPCIJE,
    PREOSTALO_D,
    SORT_OPCIJE,
    SORT_SUMARIJA,
    STATUS_OPCIJE,
    TIP_OPCIJE,
)
from .pristup import smije_pisati as _smije_pisati
from .upiti import broj_stranice as _broj_stranice
from .upiti import dispozicije_filteri as _dispozicije_filteri
from .upiti import jn_dispozicije_filteri as _jn_dispozicije_filteri
from .upiti import otpreme_filteri as _otpreme_filteri
from .upiti import redoslijed as _redoslijed
from .upiti import uvjet_like as _uvjet_like
from .upiti import uvjeti_dispozicije as _uvjeti_dispozicije
from .upiti import uvjeti_otpreme as _uvjeti_otpreme

STRANICA_VELICINA = 20


def etiketa(red: dict[str, Any]) -> str:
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


def jn_rok_prekoracen(red: dict[str, Any] | sqlite3.Row) -> bool:
    if str(red["placeno"]).upper() != "NE":
        return False
    try:
        otvaranje = date.fromisoformat(str(red["datum_otvaranja"]))
    except (TypeError, ValueError):
        return False
    return (date.today() - otvaranje).days > JN_ROK_DANA


def opcije(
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
                "label": etiketa(dict(red)),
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
                "kupac_naziv": etiketa(
                    {"naziv": red["kupac"], "oib": red["kupac_oib"]}
                ),
                "sumarija_id": red["sumarija_id"],
                "placeno": red["placeno"],
                "datum_otvaranja": red["datum_otvaranja"],
                "prekoraceno": jn_rok_prekoracen(red),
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
    opcije_redovi: list[dict[str, Any]] = []
    for red in redovi:
        opcija = {
            "value": str(red["id"]),
            "label": etiketa(dict(red)),
            "selected": trenutno is not None and red["id"] == trenutno,
        }
        if izvornik == "kupac":
            opcija["blokiran"] = bool(red["blokiran"])
        opcije_redovi.append(opcija)
    return opcije_redovi


def obrazac(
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
            unos["opcije"] = opcije(conn, polje_def, trenutni_opt, sumarija_id)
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


def pdf_url(request: Request) -> str:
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


def pdf_url_jn(request: Request) -> str:
    dopusteni = {"sekcija", "jnk_pretraga", "jnk_status", "jnk_sumarija_id"}
    parametri = {
        ime: vrijednost
        for ime, vrijednost in request.query_params.items()
        if ime in dopusteni
    }
    parametri["sekcija"] = "javno_nadmetanje"
    return "/radni/javno_nadmetanje/ispis-pdf?" + urlencode(parametri)


def pdf_url_ugovori(request: Request) -> str:
    parametri = {
        ime: vrijednost
        for ime, vrijednost in request.query_params.items()
        if ime == "sekcija" or ime.startswith("ug_")
    }
    parametri["sekcija"] = "ugovori"
    return "/radni/ugovori/ispis-pdf?" + urlencode(parametri)


def build_context(
    request: Request,
    poruka: str | None = None,
    greska: str | None = None,
    uneseno: dict[str, Any] | None = None,
    upozorenje: str | None = None,
    sekcija: str | None = None,
    izvoz: bool = False,
    izjava_uneseno: dict[str, Any] | None = None,
    novi_kupac_uneseno: dict[str, Any] | None = None,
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

    sekcija_param = sekcija or request.query_params.get("sekcija", "")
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
    if (
        (izjava_uneseno is not None or novi_kupac_uneseno is not None or _par("novi_kupac") == "1")
        and "ugovori" in dopusteni_tabovi
    ):
        aktivna_sekcija = "ugovori"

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
            red["prekoraceno"] = jn_rok_prekoracen(red)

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
        if izjava_uneseno is not None:
            fokusirani_ugovor_id = int(izjava_uneseno["ugovor_id"])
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
            if izjava_uneseno is not None:
                izjave[fokusirani_ugovor_id]["uneseno"] = izjava_uneseno.get(
                    "vrijednosti", {}
                )
                izjave[fokusirani_ugovor_id]["greska"] = izjava_uneseno.get("greska")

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
            if izjava_uneseno is not None and kljuc == "ugovori":
                fokusirani_id = int(izjava_uneseno["ugovor_id"])
            postojeci_redovi = []
            if (
                fokusirani_id is not None
                and kljuc != "blokade"
                and (
                    sekcija_param == kljuc
                    or uneseno is not None
                    or (izjava_uneseno is not None and kljuc == "ugovori")
                )
            ):
                red = conn.execute(
                    f"SELECT * FROM {KONFIG[kljuc]['tablica']} WHERE id = ?",
                    (fokusirani_id,),
                ).fetchone()
                if red is not None and _unutar_dobivenog(kljuc, dict(red)):
                    postojeci_redovi = [red]
            obrasci[kljuc] = {
                "novi": obrazac(conn, kljuc, None, scope_id, override_novi, greska_polje if override_novi else None),
                "postojeci": [
                    obrazac(conn, kljuc, red, scope_id, override_uredi, greska_polje if override_uredi else None) for red in postojeci_redovi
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

        novi_kupac_vrijednosti: dict[str, Any] = {}
        novi_kupac_greska = None
        novi_kupac_greska_polje = None
        if novi_kupac_uneseno is not None:
            novi_kupac_vrijednosti = dict(
                novi_kupac_uneseno.get("vrijednosti") or {}
            )
            novi_kupac_greska = novi_kupac_uneseno.get("greska")
            novi_kupac_greska_polje = novi_kupac_uneseno.get("greska_polje")
        elif _par("novi_kupac") == "1":
            novi_kupac_vrijednosti = {
                "godina": str(date.today().year),
                "tip": "TR",
                "datum": date.today().isoformat(),
            }
        prikazi_novi_kupac = (
            novi_kupac_uneseno is not None or _par("novi_kupac") == "1"
        ) and "ugovori" in dopusteni_tabovi

    if uneseno:
        kljuc = uneseno["kljuc"]
        zapis_id = uneseno["zapis_id"]
        izabrani_obrazac = next(
            (
                obrazac
                for obrazac in obrasci[kljuc]["postojeci"]
                if obrazac["zapis_id"] == zapis_id
            ),
            None,
        ) if zapis_id is not None else obrasci[kljuc]["novi"]
        if izabrani_obrazac is not None:
            for polje_def in izabrani_obrazac["polja"]:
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

    izvozne_sekcije = {
        "ugovori",
        "dokumenti",
        "dispozicije",
        "otpreme",
        "jn_popratnice",
        "javno_nadmetanje",
    }
    izvoz_urls = {
        kljuc: _izvoz_url(kljuc)
        for kljuc in filteri
        if kljuc in izvozne_sekcije
    }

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
        "pdf_url": pdf_url(request),
        "pdf_url_jn": pdf_url_jn(request),
        "pdf_url_ugovori": pdf_url_ugovori(request),
        "izvoz_url": izvoz_urls.get(aktivna_sekcija, ""),
        "izvoz_urls": izvoz_urls,
        "podaci_greske": uneseno,
        "prikazi_novi_kupac": prikazi_novi_kupac,
        "novi_kupac": {
            "vrijednosti": novi_kupac_vrijednosti,
            "greska": novi_kupac_greska,
            "greska_polje": novi_kupac_greska_polje,
        },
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
