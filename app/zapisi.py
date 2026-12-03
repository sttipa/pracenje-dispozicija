from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any

from .konfiguracija import (
    IZJAVE_SUM,
    IZVORI,
    JN_ROK_DANA,
    KOLICINA_D,
    KONFIG,
    OTPREMNI_ZAPISI,
)
from .kontekst import jn_rok_prekoracen
from .validacija import broj as _broj
from .validacija import checkbox as _checkbox
from .validacija import datum as _datum


class GreskaForme(ValueError):
    def __init__(self, poruka: str, polje: str | None = None):
        super().__init__(poruka)
        self.polje = polje


def dopustena_opcija(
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


def kupac_id_iz_unosa(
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
    audit(
        conn,
        "kupac",
        novi_id,
        "kreiranje",
        "Novi kupac s javnog nadmetanja.",
        korisnik_id,
    )
    return novi_id


def parse_form(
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
            vrijednosti[ime] = kupac_id_iz_unosa(conn, tekst, korisnik_id)
            continue

        if tip in {"select", "dispozicija"}:
            if polje_def.get("fiksne") is None:
                try:
                    odabrano: Any = int(tekst)
                except ValueError as exc:
                    raise ValueError(f"Odabrani {natpis.lower()} nije ispravan.") from exc
                if not dopustena_opcija(
                    conn, polje_def, odabrano, trenutni.get(ime), sumarija_id
                ):
                    if polje_def.get("izvornik") == "jn_dispozicija":
                        raise ValueError("Odabrana JN dispozicija nije dostupna.")
                    raise ValueError(f"Odabrani {natpis.lower()} nije dostupan.")
                vrijednosti[ime] = odabrano
            else:
                if not dopustena_opcija(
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


def postoji_vrsta_klasa(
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


def preostalo_ugovora(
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


def preostalo_dispozicije(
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


def kupac_blokiran(conn: sqlite3.Connection, kupac_id: int) -> bool:
    red = conn.execute("SELECT blokiran FROM kupac WHERE id = ?", (kupac_id,)).fetchone()
    return red is not None and red["blokiran"] == 1


def provjeri_jedinstveno(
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


def opis_neuskladenosti_ugovora(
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


def validiraj(
    conn: sqlite3.Connection,
    kljuc: str,
    vrijednosti: dict[str, Any],
    zapis_id: int | None,
    korisnik: dict[str, Any] | None = None,
    potvrda_ugovora: bool = False,
) -> str | None:
    if kljuc == "ugovori":
        if not dopustena_opcija(
            conn, KONFIG["ugovori"]["polja"][1], vrijednosti["kupac_id"], None
        ):
            raise ValueError("Odabrani kupac nije dostupan.")
        if not postoji_vrsta_klasa(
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
        provjeri_jedinstveno(
            conn, "dispozicija", "broj", vrijednosti["broj"], zapis_id
        )
        if not dopustena_opcija(
            conn, KONFIG["dispozicije"]["polja"][2], vrijednosti["sumarija_id"], None
        ):
            raise ValueError("Odabrana šumarija nije dostupna.")
        if kupac_blokiran(conn, vrijednosti["kupac_id"]):
            raise ValueError("Kupac je blokiran i ne može dobiti novu dispoziciju.")
        upozorenja: list[str] = []
        if not postoji_vrsta_klasa(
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
        neuskladenost = opis_neuskladenosti_ugovora(conn, ugovor_id, vrijednosti)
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
        raspolozivo = preostalo_ugovora(conn, ugovor_id, zapis_id)
        if float(vrijednosti["kolicina"]) > raspolozivo + 1e-9:
            raise GreskaForme(f"Na ugovoru je raspoloživo još {raspolozivo:.2f} m3.", "kolicina")
        return " ".join(upozorenja) or None

    if kljuc in OTPREMNI_ZAPISI:
        try:
            provjeri_jedinstveno(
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
        if kupac_blokiran(conn, dispozicija["kupac_id"]):
            raise ValueError("Kupac je blokiran i ne može primiti otpremu.")
        if vrijednosti["ponistena"] == 1:
            if not vrijednosti.get("ponistena_razlog"):
                raise ValueError("Razlog poništenja je obavezan.")
        else:
            vrijednosti["ponistena_razlog"] = None
            if dispozicija["status"] != "otvorena":
                raise ValueError("Dispozicija je zatvorena i ne prima nove otpreme.")
            raspolozivo = preostalo_dispozicije(conn, dispozicija_id, zapis_id)
            if float(vrijednosti["kolicina"]) > raspolozivo + 1e-9:
                raise GreskaForme(f"Na dispoziciji je raspoloživo još {raspolozivo:.2f} m3.", "kolicina")
        return

    if kljuc == "jn":
        if not dopustena_opcija(
            conn, KONFIG["jn"]["polja"][1], vrijednosti["kupac_id"], None
        ):
            raise ValueError("Odabrani kupac nije dostupan.")
        if not dopustena_opcija(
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
        provjeri_jedinstveno(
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
        if kupac_blokiran(conn, vrijednosti["kupac_id"]):
            raise ValueError("Kupac je blokiran i ne može dobiti novu dispoziciju.")
        if jn_rok_prekoracen(jn):
            raise ValueError(
                f"Rok od {JN_ROK_DANA} dana je istekao i javno nadmetanje nije plaćeno "
                "— nova dispozicija nije dozvoljena."
            )
        upozorenja: list[str] = []
        if not postoji_vrsta_klasa(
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
                otpremljeno = float(stara["kolicina"]) - preostalo_dispozicije(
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
        if not dopustena_opcija(
            conn, KONFIG["blokade"]["polja"][0], vrijednosti["kupac_id"], None
        ):
            raise ValueError("Odabrani kupac nije dostupan.")
        if not dopustena_opcija(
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


def audit(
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


def azuriraj_status_dispozicije(conn: sqlite3.Connection, dispozicija_id: int) -> None:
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


def poruka_integriteta(exc: sqlite3.IntegrityError) -> str:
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


def spremi_blokadu(conn: sqlite3.Connection, vrijednosti: dict[str, Any]) -> int:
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
    audit(
        conn,
        "stop_potvrda",
        potvrda_id,
        "kreiranje",
        f"STOP za kupca #{vrijednosti['kupac_id']}",
    )
    return potvrda_id


def provjeri_izjavu(conn: sqlite3.Connection, ugovor_id: int, promjena: float) -> None:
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
