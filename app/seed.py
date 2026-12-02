from __future__ import annotations

import sqlite3
import time

from . import auth, db

SUMARIJE = (
    ("JA", "Drežnica"),
    ("JB", "Jasenak"),
    ("JC", "Josipdol"),
    ("JD", "Ogulin"),
    ("JE", "Saborsko-Plaški"),
)

VRSTE = (
    ("BUKVA", "BUKVA", "vrsta:BUKVA"),
    ("BUKVA / GRAB", "BUKVA / GRAB", "vrsta:BUKVA_GRAB"),
    ("JELA", "JELA", "vrsta:JELA"),
    ("JELA / SMREKA", "JELA / SMREKA", "vrsta:JELA_SMREKA"),
    ("BOR", "BOR", "vrsta:BOR"),
    ("OTB", "OTB", "vrsta:OTB"),
    ("G.JAVOR", "G.JAVOR", "vrsta:G_JAVOR"),
    ("CER", "CER", "vrsta:CER"),
    ("O.GRAB", "O.GRAB", "vrsta:O_GRAB"),
    ("H.KITNJAK", "H.KITNJAK", "vrsta:H_KITNJAK"),
    ("OC", "OC", "vrsta:OC"),
    ("smreka", "smreka", "vrsta:SMREKA"),
    ("ARIŠ", "ARIŠ", "vrsta:ARIS"),
    ("Borovi ostali", "Borovi ostali", "vrsta:BOROVI_OSTALI"),
    ("Bagrem", "Bagrem", "vrsta:BAGREM"),
    ("Jasen", "Jasen", "vrsta:JASEN"),
    ("OMB", "OMB", "vrsta:OMB"),
    ("C.BOR", "C.BOR", "vrsta:C_BOR"),
    ("B.BOR", "B.BOR", "vrsta:B_BOR"),
    ("Bukva / javor", "Bukva / javor", "vrsta:BUKVA_JAVOR"),
    ("Mliječ", "Mliječ", "vrsta:MLIJEC"),
)

KLASE = (
    ("F-III", "F-III", "klasa:F-III"),
    ("F-II", "F-II", "klasa:F-II"),
    ("I-III", "I-III", "klasa:I-III"),
    ("I-II", "I-II", "klasa:I-II"),
    ("DDP JELA SMREKA", "DDP JELA SMREKA", "klasa:DDP_JELA_SMREKA"),
    ("Ogrjev BUKVA GRAB", "Ogrjev BUKVA GRAB", "klasa:OGRJEV_BUKVA_GRAB"),
    ("DDP BOR", "DDP BOR", "klasa:DDP_BOR"),
    ("ogrjev II kl.", "ogrjev II kl.", "klasa:OGRJEV_II_KL"),
    ("ogrjev I kl.", "ogrjev I kl.", "klasa:OGRJEV_I_KL"),
    ("sječenica", "sječenica", "klasa:SJECENICA"),
    ("celulozno drvo", "celulozno drvo", "klasa:CELULOZNO_DRVO"),
    ("TT stupovi", "TT stupovi", "klasa:TT_STUPOVI"),
    ("DDP", "DDP", "klasa:DDP"),
)

ZAMJENE_VRSTA = {
    "GRAB": "vrsta:O_GRAB",
    "JAVOR": "vrsta:G_JAVOR",
    "JELA SMREKA": "vrsta:JELA_SMREKA",
    "JELA/SMREKA": "vrsta:JELA_SMREKA",
    "BUKVA/GRAB": "vrsta:BUKVA_GRAB",
    "G JAVOR": "vrsta:G_JAVOR",
    "BOROVI OSTALI": "vrsta:BOROVI_OSTALI",
    "MLIJEČ": "vrsta:MLIJEC",
    "ARIŠ": "vrsta:ARIS",
}

ZAMJENE_KLASA = {
    "A": "klasa:I-III",
    "B": "klasa:I-III",
    "C": "klasa:I-III",
    "D": "klasa:I-III",
    "E": "klasa:I-III",
    "F": "klasa:F-III",
    "L": "klasa:F-II",
    "I": "klasa:I-III",
    "II": "klasa:I-II",
    "III": "klasa:I-III",
    "TT": "klasa:TT_STUPOVI",
    "OGRJEV": "klasa:OGRJEV_II_KL",
    "CELULOZA": "klasa:CELULOZNO_DRVO",
    "SJECENICA": "klasa:SJECENICA",
}

TIPOVI = (("TR", "trupci"), ("PR", "prostorno drvo"))

KORISNICI = (
    ("korisnik:admin", "Administrator", "admin", None, "ADM"),
    ("korisnik:komercijala", "Komercijala", "komercijala", None, "KOM"),
    ("korisnik:voditelj", "Voditelj", "voditelj", None, "VOD"),
    ("korisnik:sumarija:JA", "Šumarija Drežnica", "sumarija", "sumarija:JA", "JA"),
    ("korisnik:sumarija:JB", "Šumarija Jasenak", "sumarija", "sumarija:JB", "JB"),
    ("korisnik:sumarija:JC", "Šumarija Josipdol", "sumarija", "sumarija:JC", "JC"),
    ("korisnik:sumarija:JD", "Šumarija Ogulin", "sumarija", "sumarija:JD", "JD"),
    ("korisnik:sumarija:JE", "Šumarija Saborsko-Plaški", "sumarija", "sumarija:JE", "JE"),
)

POCETNI_PIN = "1234"


def _broj_seediranih(conn: sqlite3.Connection, tablica: str, prefiks: str) -> int:
    red = conn.execute(
        f"SELECT COUNT(*) AS broj FROM {tablica} WHERE seed_key LIKE ?",
        (prefiks + "%",),
    ).fetchone()
    return int(red["broj"])


def _id_prema_seed_key(conn: sqlite3.Connection, tablica: str, seed_key: str) -> int:
    red = conn.execute(
        f"SELECT id FROM {tablica} WHERE seed_key = ?", (seed_key,)
    ).fetchone()
    if red is None:
        raise RuntimeError(f"Nedostaje seedirani red {seed_key} u tablici {tablica}.")
    return int(red["id"])


def _seediraj_sifarnik(
    conn: sqlite3.Connection, tablica: str, kod: str, naziv: str, seed_key: str
) -> int:
    conn.execute(
        f"INSERT OR IGNORE INTO {tablica} (kod, naziv, aktivan, seed_key) "
        "VALUES (?, ?, 1, ?)",
        (kod, naziv, seed_key),
    )
    conn.execute(
        f"UPDATE {tablica} SET seed_key = ? "
        "WHERE seed_key IS NULL AND upper(trim(kod)) = upper(trim(?))",
        (seed_key, kod),
    )
    return _id_prema_seed_key(conn, tablica, seed_key)


def _norm_kod(vrijednost: str | None) -> str:
    tekst = " ".join(str(vrijednost or "").split()).upper()
    for izvor, cilj in (("Č", "C"), ("Ć", "C"), ("Ž", "Z"), ("Š", "S"), ("Đ", "D")):
        tekst = tekst.replace(izvor, cilj)
    return tekst


def _mapa_zamjene_sifarnika(
    conn: sqlite3.Connection,
    tablica: str,
    ciljevi: tuple[tuple[str, str, str], ...],
    zamjene: dict[str, str],
) -> dict[int, int]:
    ciljani_seedovi = {seed_key for _, _, seed_key in ciljevi}
    ciljani_kodovi = {_norm_kod(kod): seed_key for kod, _, seed_key in ciljevi}
    normirane_zamjene = {_norm_kod(kod): seed_key for kod, seed_key in zamjene.items()}
    mapa: dict[int, int] = {}

    for red in conn.execute(f"SELECT id, kod, seed_key FROM {tablica}").fetchall():
        if red["seed_key"] in ciljani_seedovi:
            continue
        norm = _norm_kod(red["kod"])
        cilj = ciljani_kodovi.get(norm) or normirane_zamjene.get(norm)
        if cilj is None:
            continue
        if norm in ciljani_kodovi:
            conn.execute(
                f"UPDATE {tablica} SET seed_key = ? WHERE id = ?",
                (cilj, red["id"]),
            )
            continue
        mapa[int(red["id"])] = _id_prema_seed_key(conn, tablica, cilj)
    return mapa


def _popuni_seed_key_kombinacija(conn: sqlite3.Connection) -> None:
    for _, _, vrsta_key in VRSTE:
        vrsta_id = _id_prema_seed_key(conn, "vrsta", vrsta_key)
        for _, _, klasa_key in KLASE:
            klasa_id = _id_prema_seed_key(conn, "klasa", klasa_key)
            for tip, _ in TIPOVI:
                conn.execute(
                    """
                    UPDATE vrsta_klasa SET seed_key = ?
                    WHERE seed_key IS NULL AND vrsta_id = ? AND klasa_id = ? AND tip = ?
                    """,
                    (
                        f"vrsta_klasa:{vrsta_key.removeprefix('vrsta:')}:{klasa_key.removeprefix('klasa:')}:{tip}",
                        vrsta_id,
                        klasa_id,
                        tip,
                    ),
                )


def _migriraj_sifarnike(conn: sqlite3.Connection) -> None:
    vrsta_mapa = _mapa_zamjene_sifarnika(conn, "vrsta", VRSTE, ZAMJENE_VRSTA)
    klasa_mapa = _mapa_zamjene_sifarnika(conn, "klasa", KLASE, ZAMJENE_KLASA)
    if not vrsta_mapa and not klasa_mapa:
        return

    for tablica in ("ugovor", "dispozicija"):
        postavke: list[str] = []
        parametri: list[object] = []
        uvjeti: list[str] = []
        gdje: list[object] = []
        for stupac, mapa in (("vrsta_id", vrsta_mapa), ("klasa_id", klasa_mapa)):
            if not mapa:
                continue
            wheni = " ".join("WHEN ? THEN ?" for _ in mapa)
            postavke.append(f"{stupac} = CASE {stupac} {wheni} ELSE {stupac} END")
            for staro, novo in mapa.items():
                parametri.extend((staro, novo))
            mjesta = ", ".join("?" for _ in mapa)
            uvjeti.append(f"{stupac} IN ({mjesta})")
            gdje.extend(mapa)
        conn.execute(
            f"UPDATE {tablica} SET {', '.join(postavke)} WHERE {' OR '.join(uvjeti)}",
            (*parametri, *gdje),
        )

    uvjeti_kombinacija: list[str] = []
    parametri_kombinacija: list[object] = []
    for stupac, mapa in (("vrsta_id", vrsta_mapa), ("klasa_id", klasa_mapa)):
        if not mapa:
            continue
        mjesta = ", ".join("?" for _ in mapa)
        uvjeti_kombinacija.append(f"{stupac} IN ({mjesta})")
        parametri_kombinacija.extend(mapa)
    conn.execute(
        f"DELETE FROM vrsta_klasa WHERE {' OR '.join(uvjeti_kombinacija)}",
        parametri_kombinacija,
    )

    for tablica, mapa in (("vrsta", vrsta_mapa), ("klasa", klasa_mapa)):
        if not mapa:
            continue
        mjesta = ", ".join("?" for _ in mapa)
        conn.execute(f"DELETE FROM {tablica} WHERE id IN ({mjesta})", list(mapa))


def seed_database(max_pokusaja: int = 5) -> None:
    if max_pokusaja < 1:
        raise ValueError("max_pokusaja mora biti pozitivan broj.")
    for pokusaj in range(max_pokusaja):
        try:
            db.init_schema()
            with db.connect() as conn:
                with db.transaction(conn):
                    for kod, naziv in SUMARIJE:
                        _seediraj_sifarnik(conn, "sumarija", kod, naziv, f"sumarija:{kod}")

                    for kod, naziv, seed_key in VRSTE:
                        _seediraj_sifarnik(conn, "vrsta", kod, naziv, seed_key)

                    for kod, naziv, seed_key in KLASE:
                        _seediraj_sifarnik(conn, "klasa", kod, naziv, seed_key)

                    for _, _, vrsta_key in VRSTE:
                        vrsta_id = _id_prema_seed_key(conn, "vrsta", vrsta_key)
                        for _, _, klasa_key in KLASE:
                            klasa_id = _id_prema_seed_key(conn, "klasa", klasa_key)
                            for tip, _ in TIPOVI:
                                conn.execute(
                                    "INSERT OR IGNORE INTO vrsta_klasa "
                                    "(vrsta_id, klasa_id, tip, aktivan, seed_key) "
                                    "VALUES (?, ?, ?, 1, ?)",
                                    (
                                        vrsta_id,
                                        klasa_id,
                                        tip,
                                        f"vrsta_klasa:{vrsta_key.removeprefix('vrsta:')}:{klasa_key.removeprefix('klasa:')}:{tip}",
                                    ),
                                )

                    _migriraj_sifarnike(conn)
                    _popuni_seed_key_kombinacija(conn)

                    for seed_key, ime, uloga, sumarija_key, kod in KORISNICI:
                        sumarija_id = None
                        if sumarija_key is not None:
                            sumarija_id = _id_prema_seed_key(conn, "sumarija", sumarija_key)
                        pin_hash = auth.hash_pin(POCETNI_PIN, kod.lower())
                        conn.execute(
                            "INSERT OR IGNORE INTO korisnik "
                            "(ime, uloga, sumarija_id, aktivan, kod, pin_hash, seed_key) "
                            "VALUES (?, ?, ?, 1, ?, ?, ?)",
                            (ime, uloga, sumarija_id, kod, pin_hash, seed_key),
                        )
                        conn.execute(
                            """
                            UPDATE korisnik
                            SET kod = ?, pin_hash = ?
                            WHERE seed_key = ? AND (kod IS NULL OR pin_hash IS NULL)
                            """,
                            (kod, pin_hash, seed_key),
                        )
            return
        except sqlite3.OperationalError as exc:
            if db.is_lock_error(exc) and pokusaj + 1 < max_pokusaja:
                time.sleep(0.05 * (pokusaj + 1))
                continue
            raise


def main() -> None:
    seed_database()
    with db.connect() as conn:
        sumarije = _broj_seediranih(conn, "sumarija", "sumarija:")
        vrste = _broj_seediranih(conn, "vrsta", "vrsta:")
        klase = _broj_seediranih(conn, "klasa", "klasa:")
        kombinacije = _broj_seediranih(conn, "vrsta_klasa", "vrsta_klasa:")
        korisnici = _broj_seediranih(conn, "korisnik", "korisnik:")
    print(
        f"OK: shema spremna; {sumarije} šumarija; {vrste} vrsta; "
        f"{klase} klasa; {kombinacije} kombinacija; {korisnici} korisnika"
    )


if __name__ == "__main__":
    main()
