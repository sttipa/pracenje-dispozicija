from __future__ import annotations

import argparse
import math
import re
import sqlite3
import warnings
from collections import defaultdict
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any

warnings.filterwarnings("ignore", message="Unknown extension is not supported")
warnings.filterwarnings("ignore", message="Conditional Formatting extension is not supported")

from openpyxl import load_workbook

from . import db

GODINA = 2026
DEFAULT_EXCEL = (
    Path(__file__).resolve().parent.parent
    / "instance"
    / "uvoz"
    / "V1_Komercijala_TABLICA_2026.xlsx"
)

LISTOVI = (
    {
        "sheet": "TRUPCI_STANJE",
        "naziv": 3,
        "vrsta": 4,
        "proizvod": None,
        "kolicina": 5,
        "tip": "TR",
        "opis": "trupci",
    },
    {
        "sheet": "PROSTORNO_STANJE",
        "naziv": 3,
        "vrsta": 4,
        "proizvod": 5,
        "kolicina": 6,
        "tip": "PR",
        "opis": "prostorno drvo",
    },
)

ALIJESE_VRSTA = {
    "JELA/SMREKA": "JELA / SMREKA",
    "JELA SMREKA": "JELA / SMREKA",
    "JELA /SMREKA": "JELA / SMREKA",
    "G JAVOR": "G.JAVOR",
    "O GRAB": "O.GRAB",
    "BUKVA/GRAB": "BUKVA / GRAB",
    "OSTALA TVRDA BJELOGORICA (OTB)": "OTB",
    "OSTALA TVRDA BJELOGORICA": "OTB",
}

KLASA_KODOVI = (
    "F-III",
    "F-II",
    "I-III",
    "I-II",
    "DDP JELA SMREKA",
    "Ogrjev BUKVA GRAB",
    "DDP BOR",
    "ogrjev II kl.",
    "ogrjev I kl.",
    "sječenica",
    "celulozno drvo",
    "TT stupovi",
    "DDP",
)

NAZIVI_KLASA = {kod: kod for kod in KLASA_KODOVI}

ZADANA_KLASA = {"TR": "I-III", "PR": "DDP"}


def _tekst(vrijednost: Any) -> str:
    if vrijednost is None:
        return ""
    return " ".join(str(vrijednost).split())


def _norm(vrijednost: Any) -> str:
    return _tekst(vrijednost).upper()


def _broj(vrijednost: Any) -> float | None:
    if isinstance(vrijednost, bool) or not isinstance(vrijednost, (int, float)):
        return None
    broj = float(vrijednost)
    if not math.isfinite(broj) or broj <= 0:
        return None
    return broj


def _oib(vrijednost: Any) -> str | None:
    if isinstance(vrijednost, float) and vrijednost.is_integer():
        tekst = str(int(vrijednost))
    else:
        tekst = _tekst(vrijednost)
    if len(tekst) < 6:
        return None
    return tekst


def _norm_vrsta(vrijednost: Any) -> str:
    tekst = _norm(vrijednost)
    return ALIJESE_VRSTA.get(tekst, tekst)


def _bez_dijakritika(tekst: str) -> str:
    for izvor, cilj in (("Č", "C"), ("Ć", "C"), ("Ž", "Z"), ("Š", "S"), ("Đ", "D")):
        tekst = tekst.replace(izvor, cilj)
    return tekst


def _normaliziraj_klasu(vrijednost: Any) -> str | None:
    tekst = _tekst(vrijednost)
    if not tekst:
        return None

    norm = _bez_dijakritika(_norm(tekst))
    for kod in KLASA_KODOVI:
        if _bez_dijakritika(_norm(kod)) == norm:
            return kod

    legacy = {
        "F": "F-III",
        "L": "F-II",
        "I": "I-III",
        "II": "I-II",
        "III": "I-III",
        "TT": "TT stupovi",
        "OGRJEV": "ogrjev II kl.",
        "OGRJEV I KL": "ogrjev I kl.",
        "OGRJEV II KL": "ogrjev II kl.",
        "CELULOZA": "celulozno drvo",
        "SJECENICA": "sječenica",
    }
    if norm in legacy:
        return legacy[norm]

    if re.search(r"\bF\s*-\s*III\b", norm):
        return "F-III"
    if re.search(r"\bF\s*-\s*II\b", norm):
        return "F-II"
    if re.search(r"\bI\s*-\s*III\b", norm):
        return "I-III"
    if re.search(r"\bI\s*-\s*II\b", norm):
        return "I-II"
    return None


def _klasa_iz_proizvoda(proizvod: Any) -> str | None:
    return _normaliziraj_klasu(proizvod)


def _ucitaj_oibove(workbook: Any) -> dict[str, str]:
    oibovi: dict[str, str] = {}
    izvori = (
        ("UG_TR_2026", 0, 1, 2),
        ("UG_TR_2026", 10, 11, 2),
        ("UGOVOR_TRUPCI", 1, 2, 2),
        ("UG_PD_2026", 0, 1, 2),
    )
    for ime_lista, stupac_oib, stupac_naziv, prvi_red in izvori:
        if ime_lista not in workbook.sheetnames:
            continue
        worksheet = workbook[ime_lista]
        for red in worksheet.iter_rows(min_row=prvi_red, values_only=True):
            if len(red) <= max(stupac_oib, stupac_naziv):
                continue
            naziv = _norm(red[stupac_naziv])
            oib = _oib(red[stupac_oib])
            if naziv and oib and naziv not in oibovi:
                oibovi[naziv] = oib
    return oibovi


def _ucitaj_proizvode_trupaca(workbook: Any) -> dict[tuple[str, str], list[tuple[str, float]]]:
    proizvodi: dict[tuple[str, str], list[tuple[str, float]]] = defaultdict(list)
    if "UG_TR_2026" not in workbook.sheetnames:
        return proizvodi
    worksheet = workbook["UG_TR_2026"]
    for red in worksheet.iter_rows(min_row=2, values_only=True):
        if len(red) <= 18:
            continue
        naziv = _norm(red[11])
        vrsta = _norm_vrsta(red[2])
        proizvod = _tekst(red[13])
        kolicina = _broj(red[18])
        if naziv and vrsta and proizvod and kolicina is not None:
            proizvodi[(naziv, vrsta)].append((proizvod, kolicina))
    return proizvodi


def _ucitaj_staro_mp(workbook: Any) -> dict[tuple[str, str, str], list[str]]:
    mape: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    if "Staro_MP" not in workbook.sheetnames:
        return mape

    worksheet = workbook["Staro_MP"]
    posljednji_kupac = ""
    for red in worksheet.iter_rows(min_row=2, values_only=True):
        if len(red) <= 11:
            continue

        kupac = _tekst(red[1])
        if kupac:
            posljednji_kupac = kupac
        kod = _normaliziraj_klasu(red[5])
        vrsta = _norm_vrsta(red[9])
        if not posljednji_kupac or not kod or not vrsta:
            continue

        oznaka_tipa = _norm(red[11])
        tipovi = ["TR", "PR"] if not oznaka_tipa else (["TR"] if oznaka_tipa == "TR" else ["PR"])
        for tip in tipovi:
            kljuc = (_norm(posljednji_kupac), vrsta, tip)
            if kod not in mape[kljuc]:
                mape[kljuc].append(kod)
    return mape


def _dobavi_sifarnik(
    conn: sqlite3.Connection, tablica: str, kod: Any, naziv: Any = None
) -> int:
    kod_tekst = _norm(kod) or "NEPOZNATO"
    red = conn.execute(
        f"SELECT id, naziv FROM {tablica} WHERE upper(trim(kod)) = ?", (kod_tekst,)
    ).fetchone()
    if red is not None:
        if tablica == "klasa" and _norm(red["naziv"]).startswith("KLASA "):
            conn.execute(
                "UPDATE klasa SET naziv = ? WHERE id = ?",
                (NAZIVI_KLASA.get(kod_tekst, _tekst(naziv) or kod_tekst), red["id"]),
            )
        return int(red["id"])
    cur = conn.execute(
        f"INSERT INTO {tablica} (kod, naziv, aktivan) VALUES (?, ?, 1)",
        (kod_tekst, _tekst(naziv) or kod_tekst),
    )
    return int(cur.lastrowid)


def _osiguraj_kombinaciju(
    conn: sqlite3.Connection, vrsta_id: int, klasa_id: int, tip: str
) -> int:
    red = conn.execute(
        """
        SELECT id FROM vrsta_klasa
        WHERE vrsta_id = ? AND klasa_id = ? AND tip = ?
        """,
        (vrsta_id, klasa_id, tip),
    ).fetchone()
    if red is not None:
        return int(red["id"])
    cur = conn.execute(
        """
        INSERT INTO vrsta_klasa (vrsta_id, klasa_id, tip, aktivan)
        VALUES (?, ?, ?, 1)
        """,
        (vrsta_id, klasa_id, tip),
    )
    return int(cur.lastrowid)


def _dobavi_kupca(
    conn: sqlite3.Connection,
    naziv: str,
    oibovi: dict[str, str],
    kupci_po_kljucu: dict[str, int],
) -> tuple[int, bool]:
    kljuc = _norm(naziv)
    kupac_id = kupci_po_kljucu.get(kljuc)
    if kupac_id is not None:
        if oibovi.get(kljuc):
            conn.execute(
                "UPDATE kupac SET oib = coalesce(oib, ?) WHERE id = ?",
                (oibovi[kljuc], kupac_id),
            )
        return kupac_id, False

    oib = oibovi.get(kljuc)
    try:
        cur = conn.execute(
            """
            INSERT INTO kupac (naziv, oib, blokiran, napomena)
            VALUES (?, ?, 0, 'Uvezeno iz Excela')
            """,
            (naziv, oib),
        )
    except sqlite3.IntegrityError:
        cur = conn.execute(
            """
            INSERT INTO kupac (naziv, blokiran, napomena)
            VALUES (?, 0, 'Uvezeno iz Excela')
            """,
            (naziv,),
        )
    kupac_id = int(cur.lastrowid)
    kupci_po_kljucu[kljuc] = kupac_id
    return kupac_id, True


def _pripremi_redove(workbook: Any) -> tuple[dict[tuple[str, str, str, str], float], dict[str, str]]:
    proizvodi = _ucitaj_proizvode_trupaca(workbook)
    staro_mp = _ucitaj_staro_mp(workbook)
    agregirano: dict[tuple[str, str, str, str], float] = defaultdict(float)
    nazivi: dict[str, str] = {}

    for definicija in LISTOVI:
        if definicija["sheet"] not in workbook.sheetnames:
            continue
        worksheet = workbook[definicija["sheet"]]
        for red in worksheet.iter_rows(min_row=3, values_only=True):
            indeksi = (definicija["naziv"], definicija["vrsta"], definicija["kolicina"])
            if definicija["proizvod"] is not None:
                indeksi += (definicija["proizvod"],)
            if len(red) <= max(indeksi):
                continue

            kupac = _tekst(red[definicija["naziv"]])
            vrsta = _norm_vrsta(red[definicija["vrsta"]])
            kolicina = _broj(red[definicija["kolicina"]])
            if not kupac or not vrsta or kolicina is None:
                continue

            kljuc_kupca = _norm(kupac)
            nazivi.setdefault(kljuc_kupca, kupac)
            tip = definicija["tip"]
            kodovi_iz_staro = staro_mp.get((kljuc_kupca, vrsta, tip), [])

            proizvodi_iz_retka: list[tuple[str, float]] = []
            if definicija["proizvod"] is not None:
                proizvod = _tekst(red[definicija["proizvod"]])
                proizvodi_iz_retka.append((proizvod, kolicina))
            else:
                proizvodi_iz_retka = proizvodi.get((kljuc_kupca, vrsta), [])

            if not proizvodi_iz_retka:
                proizvodi_iz_retka = [("", kolicina)]

            for proizvod, kolicina_proizvoda in proizvodi_iz_retka:
                klasa = _klasa_iz_proizvoda(proizvod)
                if klasa is None:
                    klasa = kodovi_iz_staro[0] if kodovi_iz_staro else ZADANA_KLASA[tip]
                kljuc = (kljuc_kupca, vrsta, klasa, tip)
                agregirano[kljuc] += kolicina_proizvoda

    return agregirano, nazivi


def uvozi_kupce_i_ugovore(
    izvor: bytes | str | Path, naziv_datoteke: str = "V1_Komercijala_TABLICA_2026.xlsx"
) -> dict[str, Any]:
    if isinstance(izvor, (str, Path)):
        sadrzaj = Path(izvor).read_bytes()
    else:
        sadrzaj = izvor

    try:
        workbook = load_workbook(BytesIO(sadrzaj), data_only=True, read_only=True)
    except Exception as exc:
        raise ValueError(f"Datoteka nije ispravan Excel: {exc}") from exc
    agregirano, nazivi = _pripremi_redove(workbook)
    oibovi = _ucitaj_oibove(workbook)

    novi_kupci = 0
    novi_ugovori = 0
    postojeci_ugovori = 0

    with db.connect() as conn:
        with db.transaction(conn):
            kupci_po_kljucu = {
                _norm(red["naziv"]): int(red["id"])
                for red in conn.execute("SELECT id, naziv FROM kupac")
            }
            for (kljuc_kupca, vrsta, klasa, tip), kolicina in sorted(agregirano.items()):
                kupac_id, kreiran = _dobavi_kupca(
                    conn, nazivi[kljuc_kupca], oibovi, kupci_po_kljucu
                )
                if kreiran:
                    novi_kupci += 1
                vrsta_id = _dobavi_sifarnik(conn, "vrsta", vrsta, vrsta)
                klasa_id = _dobavi_sifarnik(
                    conn, "klasa", klasa, NAZIVI_KLASA.get(klasa, klasa)
                )
                _osiguraj_kombinaciju(conn, vrsta_id, klasa_id, tip)

                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO ugovor
                    (godina, kupac_id, vrsta_id, klasa_id, tip, kolicina_ugovorena, napomena)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        GODINA,
                        kupac_id,
                        vrsta_id,
                        klasa_id,
                        tip,
                        round(kolicina, 2),
                        f"Uvezeno iz Excela: {vrsta} / {klasa} / {tip}",
                    ),
                )
                if cur.rowcount:
                    novi_ugovori += 1
                else:
                    postojeci_ugovori += 1

            poruka = (
                f"Uvezeno {novi_kupci} novih kupaca i {novi_ugovori} novih ugovora; "
                f"{postojeci_ugovori} ugovora već postoji."
            )
            conn.execute(
                """
                INSERT INTO uvoz_csv (datoteka, status, poruka, datum)
                VALUES (?, 'uvažen', ?, ?)
                """,
                (naziv_datoteke, poruka, date.today().isoformat()),
            )
            conn.execute(
                """
                INSERT INTO audit (entitet, entitet_id, radnja, opis, datum)
                VALUES ('uvoz', 0, 'uvoz', ?, ?)
                """,
                (f"{naziv_datoteke}: {poruka}", date.today().isoformat()),
            )

    return {
        "poruka": poruka,
        "novi_kupci": novi_kupci,
        "novi_ugovori": novi_ugovori,
        "postojeci_ugovori": postojeci_ugovori,
        "ukupno_ugovora": len(agregirano),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Uvozi kupce i ugovore iz Excel tablice.")
    parser.add_argument(
        "datoteka",
        nargs="?",
        default=str(DEFAULT_EXCEL),
        help="Putanja do .xlsx datoteke (zadano: instance/uvoz/V1_Komercijala_TABLICA_2026.xlsx).",
    )
    argumenti = parser.parse_args()
    putanja = Path(argumenti.datoteka)
    if not putanja.exists():
        raise SystemExit(f"Datoteka ne postoji: {putanja}")
    rezultat = uvozi_kupce_i_ugovore(putanja, putanja.name)
    print(f"OK: {rezultat['poruka']}")


if __name__ == "__main__":
    main()
