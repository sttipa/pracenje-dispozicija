from __future__ import annotations

import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Sequence

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
DEFAULT_DB_PATH = ROOT / "instance" / "dispozicije.db"


def db_path() -> Path:
    putanja = os.environ.get("DISPOZICIJE_DB")
    return Path(putanja) if putanja else DEFAULT_DB_PATH


def normaliziraj_tekst(vrijednost: Any) -> str:
    tekst = " ".join(str(vrijednost or "").split())
    tekst = tekst.replace("Đ", "D").replace("đ", "d")
    razlozeno = unicodedata.normalize("NFKD", tekst)
    return "".join(
        znak for znak in razlozeno if not unicodedata.combining(znak)
    ).casefold()


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.create_function("norm_tekst", 1, normaliziraj_tekst, deterministic=True)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()


def _migriraj_korisnik_prijavu(conn: sqlite3.Connection) -> None:
    red = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'korisnik'"
    ).fetchone()
    if red is None:
        return

    postojeci_sql = red["sql"] or ""
    stupci = {redak["name"] for redak in conn.execute("PRAGMA table_info(korisnik)")}
    treba_rebuild = (
        "'admin'" not in postojeci_sql
        or "kod" not in stupci
        or "pin_hash" not in stupci
    )
    if not treba_rebuild:
        return

    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    match = re.search(r"CREATE TABLE IF NOT EXISTS korisnik \(.*?\n\);", ddl, re.S)
    if match is None:
        raise RuntimeError("Nije moguće pronaći DDL za tablicu korisnik.")
    ddl_novi = match.group(0).replace(
        "CREATE TABLE IF NOT EXISTS korisnik", "CREATE TABLE korisnik_novi", 1
    )
    redoslijed = ("id", "ime", "uloga", "sumarija_id", "aktivan", "kod", "pin_hash", "seed_key")
    kopirani = [stupac for stupac in redoslijed if stupac in stupci]
    popis = ", ".join(kopirani)

    strani_kljucevi = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(conn):
            conn.execute("DROP INDEX IF EXISTS ux_korisnik_kod")
            conn.execute("DROP TABLE IF EXISTS korisnik_novi")
            conn.execute(ddl_novi)
            conn.execute(f"INSERT INTO korisnik_novi ({popis}) SELECT {popis} FROM korisnik")
            conn.execute("DROP TABLE korisnik")
            conn.execute("ALTER TABLE korisnik_novi RENAME TO korisnik")
    finally:
        conn.execute(f"PRAGMA foreign_keys = {strani_kljucevi}")


def _migriraj_kupac_blokadu_do(conn: sqlite3.Connection) -> None:
    red = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'kupac'"
    ).fetchone()
    if red is None or "blokada_do IS NOT NULL" not in (red["sql"] or ""):
        return

    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    match = re.search(r"CREATE TABLE IF NOT EXISTS kupac \(.*?\n\);", ddl, re.S)
    if match is None:
        raise RuntimeError("Nije moguće pronaći DDL za tablicu kupac.")
    ddl_novi = match.group(0).replace(
        "CREATE TABLE IF NOT EXISTS kupac", "CREATE TABLE kupac_novi", 1
    )

    strani_kljucevi = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(conn):
            conn.execute("DROP INDEX IF EXISTS ux_kupac_oib")
            conn.execute(ddl_novi)
            conn.execute(
                """
                INSERT INTO kupac_novi (
                    id, naziv, oib, napomena, blokiran, blokada_razlog,
                    blokada_od, blokada_do, blokada_user_id, blokada_at, seed_key
                )
                SELECT
                    id, naziv, oib, napomena, blokiran, blokada_razlog,
                    blokada_od, blokada_do, blokada_user_id, blokada_at, seed_key
                FROM kupac
                """
            )
            conn.execute("DROP TABLE kupac")
            conn.execute("ALTER TABLE kupac_novi RENAME TO kupac")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_kupac_oib ON kupac(upper(trim(oib)))"
            )
    finally:
        conn.execute(f"PRAGMA foreign_keys = {strani_kljucevi}")


def _migriraj_kupac_blokada_razlog(conn: sqlite3.Connection) -> None:
    red = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'kupac'"
    ).fetchone()
    if red is None or "length(trim(coalesce(blokada_razlog" not in (red["sql"] or ""):
        return

    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    match = re.search(r"CREATE TABLE IF NOT EXISTS kupac \(.*?\n\);", ddl, re.S)
    if match is None:
        raise RuntimeError("Nije moguće pronaći DDL za tablicu kupac.")
    ddl_novi = match.group(0).replace(
        "CREATE TABLE IF NOT EXISTS kupac", "CREATE TABLE kupac_novi", 1
    )

    strani_kljucevi = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(conn):
            conn.execute("DROP INDEX IF EXISTS ux_kupac_oib")
            conn.execute("DROP TABLE IF EXISTS kupac_novi")
            conn.execute(ddl_novi)
            conn.execute(
                """
                INSERT INTO kupac_novi (
                    id, naziv, oib, napomena, blokiran, blokada_razlog,
                    blokada_od, blokada_do, blokada_user_id, blokada_at, seed_key
                )
                SELECT
                    id, naziv, oib, napomena, blokiran, blokada_razlog,
                    blokada_od, blokada_do, blokada_user_id, blokada_at, seed_key
                FROM kupac
                """
            )
            conn.execute("DROP TABLE kupac")
            conn.execute("ALTER TABLE kupac_novi RENAME TO kupac")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_kupac_oib ON kupac(upper(trim(oib)))"
            )
    finally:
        conn.execute(f"PRAGMA foreign_keys = {strani_kljucevi}")


def _migriraj_dispozicija_bez_vrsta_klasa_fk(conn: sqlite3.Connection) -> None:
    red = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'dispozicija'"
    ).fetchone()
    if red is None or "REFERENCES vrsta_klasa" not in (red["sql"] or ""):
        return

    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    match = re.search(r"CREATE TABLE IF NOT EXISTS dispozicija \(.*?\n\);", ddl, re.S)
    if match is None:
        raise RuntimeError("Nije moguće pronaći DDL za tablicu dispozicija.")
    ddl_novi = match.group(0).replace(
        "CREATE TABLE IF NOT EXISTS dispozicija", "CREATE TABLE dispozicija_novi", 1
    )

    strani_kljucevi = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(conn):
            conn.execute("DROP INDEX IF EXISTS ux_dispozicija_broj")
            conn.execute("DROP TABLE IF EXISTS dispozicija_novi")
            conn.execute(ddl_novi)
            conn.execute(
                """
                INSERT INTO dispozicija_novi (
                    id, broj, godina, sumarija_id, kupac_id, ugovor_id, vrsta_id,
                    klasa_id, tip, kolicina, datum_izdavanja, napomena, status,
                    created_by, created_at, closed_at, seed_key
                )
                SELECT
                    id, broj, godina, sumarija_id, kupac_id, ugovor_id, vrsta_id,
                    klasa_id,
                    CASE tip WHEN 'O' THEN 'TR' WHEN 'D' THEN 'PR' ELSE tip END,
                    kolicina, datum_izdavanja, napomena, status,
                    created_by, created_at, closed_at,
                    CASE
                        WHEN seed_key IS NOT NULL AND substr(seed_key, -1) = 'O'
                            THEN substr(seed_key, 1, length(seed_key) - 1) || 'TR'
                        WHEN seed_key IS NOT NULL AND substr(seed_key, -1) = 'D'
                            THEN substr(seed_key, 1, length(seed_key) - 1) || 'PR'
                        ELSE seed_key
                    END
                FROM dispozicija
                """
            )
            conn.execute("DROP TABLE dispozicija")
            conn.execute("ALTER TABLE dispozicija_novi RENAME TO dispozicija")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_dispozicija_broj "
                "ON dispozicija(upper(trim(broj)))"
            )
    finally:
        conn.execute(f"PRAGMA foreign_keys = {strani_kljucevi}")


def _migriraj_tipove_tr_pr(conn: sqlite3.Connection) -> None:
    indeksi = {
        "ux_vrsta_klasa_kombinacija": (
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_vrsta_klasa_kombinacija "
            "ON vrsta_klasa(vrsta_id, klasa_id, tip)"
        ),
        "ux_ugovor_kljuc": (
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_ugovor_kljuc "
            "ON ugovor(godina, kupac_id, vrsta_id, klasa_id, tip)"
        ),
        "ux_dispozicija_broj": (
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_dispozicija_broj "
            "ON dispozicija(upper(trim(broj)))"
        ),
    }
    konfiguracije = (
        (
            "vrsta_klasa",
            ("id", "vrsta_id", "klasa_id", "tip", "aktivan", "seed_key"),
            ("ux_vrsta_klasa_kombinacija",),
        ),
        (
            "ugovor",
            (
                "id", "godina", "kupac_id", "vrsta_id", "klasa_id", "tip",
                "kolicina_ugovorena", "napomena", "seed_key",
            ),
            ("ux_ugovor_kljuc",),
        ),
        (
            "dispozicija",
            (
                "id", "broj", "godina", "sumarija_id", "kupac_id", "ugovor_id",
                "vrsta_id", "klasa_id", "tip", "kolicina", "datum_izdavanja",
                "napomena", "status", "created_by", "created_at", "closed_at", "seed_key",
            ),
            ("ux_dispozicija_broj",),
        ),
    )
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")

    for tablica, stupci, nazivi_indeksa in konfiguracije:
        red = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (tablica,)
        ).fetchone()
        if red is None:
            continue
        postojeci_sql = red["sql"] or ""
        tipovi = {
            zapis[0]
            for zapis in conn.execute(f"SELECT DISTINCT tip FROM {tablica}").fetchall()
        }
        if not (tipovi & {"O", "D"}) and "'TR'" in postojeci_sql:
            continue

        match = re.search(
            rf"CREATE TABLE IF NOT EXISTS {tablica} \(.*?\n\);", ddl, re.S
        )
        if match is None:
            raise RuntimeError(f"Nije moguće pronaći DDL za tablicu {tablica}.")
        ddl_novi = match.group(0).replace(
            f"CREATE TABLE IF NOT EXISTS {tablica}",
            f"CREATE TABLE {tablica}_novi",
            1,
        )
        izrazi: list[str] = []
        for stupac in stupci:
            if stupac == "tip":
                izrazi.append(
                    "CASE tip WHEN 'O' THEN 'TR' WHEN 'D' THEN 'PR' ELSE tip END"
                )
            elif stupac == "seed_key":
                izrazi.append(
                    "CASE "
                    "WHEN seed_key LIKE '%:O' THEN substr(seed_key, 1, length(seed_key) - 1) || 'TR' "
                    "WHEN seed_key LIKE '%:D' THEN substr(seed_key, 1, length(seed_key) - 1) || 'PR' "
                    "ELSE seed_key END"
                )
            else:
                izrazi.append(stupac)
        popis = ", ".join(stupci)
        odabir = ", ".join(izrazi)

        strani_kljucevi = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            with transaction(conn):
                for naziv in nazivi_indeksa:
                    conn.execute(f"DROP INDEX IF EXISTS {naziv}")
                conn.execute(f"DROP TABLE IF EXISTS {tablica}_novi")
                conn.execute(ddl_novi)
                conn.execute(
                    f"INSERT INTO {tablica}_novi ({popis}) SELECT {odabir} FROM {tablica}"
                )
                conn.execute(f"DROP TABLE {tablica}")
                conn.execute(f"ALTER TABLE {tablica}_novi RENAME TO {tablica}")
                for naziv in nazivi_indeksa:
                    conn.execute(indeksi[naziv])
        finally:
            conn.execute(f"PRAGMA foreign_keys = {strani_kljucevi}")


def _migriraj_jn(conn: sqlite3.Connection) -> None:
    stupci = {red["name"] for red in conn.execute("PRAGMA table_info(dispozicija)")}
    if "jn_id" not in stupci:
        conn.execute(
            "ALTER TABLE dispozicija ADD COLUMN jn_id INTEGER REFERENCES jn(id)"
        )
    if "javna_nabava" not in stupci:
        conn.execute(
            "ALTER TABLE dispozicija ADD COLUMN javna_nabava INTEGER NOT NULL "
            "DEFAULT 0 CHECK (javna_nabava IN (0, 1))"
        )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_jn_kljuc "
        "ON jn(upper(trim(broj)), kupac_id, sumarija_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_jn_sumarija ON jn(sumarija_id, datum_otvaranja)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_dispozicija_jn ON dispozicija(jn_id)"
    )


def _migriraj_dispozicija_povratak(conn: sqlite3.Connection) -> None:
    stupci = {red["name"] for red in conn.execute("PRAGMA table_info(dispozicija)")}
    if "kolicina_eff" not in stupci:
        conn.execute(
            "ALTER TABLE dispozicija ADD COLUMN kolicina_eff REAL "
            "CHECK (kolicina_eff IS NULL OR (kolicina_eff >= 0 AND kolicina_eff < 1e308))"
        )
    if "povratak_ugovoru" not in stupci:
        conn.execute(
            "ALTER TABLE dispozicija ADD COLUMN povratak_ugovoru REAL "
            "CHECK (povratak_ugovoru IS NULL OR (povratak_ugovoru >= 0 AND povratak_ugovoru < 1e308))"
        )
    if "zatvorena_po" not in stupci:
        conn.execute(
            "ALTER TABLE dispozicija ADD COLUMN zatvorena_po INTEGER REFERENCES korisnik(id)"
        )
    if "zatvorena_napomena" not in stupci:
        conn.execute("ALTER TABLE dispozicija ADD COLUMN zatvorena_napomena TEXT")


SCHEMA_VERZIJA = 3


def _env_int(ime: str, zadano: int) -> int:
    try:
        vrijednost = int(os.environ.get(ime, "").strip())
    except (TypeError, ValueError):
        return zadano
    return vrijednost if vrijednost > 0 else zadano


def _ima_tablica(conn: sqlite3.Connection) -> bool:
    broj = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchone()[0]
    return int(broj) > 0


def _backup_dir() -> Path:
    vrijednost = os.environ.get("DISPOZICIJE_BACKUP_DIR", "").strip()
    return Path(vrijednost) if vrijednost else db_path().parent / "backups"


def _ocisti_backupove(direktorij: Path, zadrzi: int) -> None:
    datoteke = sorted(
        direktorij.glob("dispozicije-*.db"),
        key=lambda putanja: putanja.name,
        reverse=True,
    )
    for stara in datoteke[zadrzi:]:
        try:
            stara.unlink()
        except OSError:
            pass


def napravi_backup(conn: sqlite3.Connection) -> Path | None:
    """Napravi online kopiju baze prije migracije. Vraća putanju ili None."""
    if str(db_path()) == ":memory:":
        return None
    direktorij = _backup_dir()
    direktorij.mkdir(parents=True, exist_ok=True)
    naziv = "dispozicije-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".db"
    odrediste = direktorij / naziv
    cilj = sqlite3.connect(odrediste)
    try:
        conn.backup(cilj)
    finally:
        cilj.close()
    _ocisti_backupove(direktorij, _env_int("DISPOZICIJE_BACKUP_KOPIJA", 5))
    return odrediste


def _migracija_1(conn: sqlite3.Connection) -> None:
    """Konsolidira sve povijesne migracije do verzije 1."""
    _migriraj_korisnik_prijavu(conn)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    _migriraj_kupac_blokadu_do(conn)
    _migriraj_kupac_blokada_razlog(conn)
    _migriraj_tipove_tr_pr(conn)
    _migriraj_dispozicija_bez_vrsta_klasa_fk(conn)
    _migriraj_jn(conn)
    _migriraj_dispozicija_povratak(conn)


def _migracija_2(conn: sqlite3.Connection) -> None:
    """Dodaje kompozitne indekse za česte filtre i sortiranja."""
    indeksi = (
        "CREATE INDEX IF NOT EXISTS ix_ugovor_kupac ON ugovor(kupac_id)",
        "CREATE INDEX IF NOT EXISTS ix_dispozicija_sumarija "
        "ON dispozicija(sumarija_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_dispozicija_ugovor ON dispozicija(ugovor_id)",
        "CREATE INDEX IF NOT EXISTS ix_otprema_dispozicija ON otprema(dispozicija_id)",
        "CREATE INDEX IF NOT EXISTS ix_otprema_datum ON otprema(datum)",
        "CREATE INDEX IF NOT EXISTS ix_audit_datum ON audit(datum, id)",
        "CREATE INDEX IF NOT EXISTS ix_audit_entitet ON audit(entitet, entitet_id)",
    )
    for sql in indeksi:
        conn.execute(sql)


def _migracija_3(conn: sqlite3.Connection) -> None:
    """Veže popratnice na šumariju i dopušta ugovor s nultom osnovicom."""
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")

    strani_kljucevi = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(conn):
            stupci = {
                red["name"] for red in conn.execute("PRAGMA table_info(otprema)")
            }
            if "sumarija_id" not in stupci:
                conn.execute(
                    "ALTER TABLE otprema ADD COLUMN sumarija_id INTEGER "
                    "REFERENCES sumarija(id)"
                )
            conn.execute(
                """
                UPDATE otprema
                SET sumarija_id = (
                    SELECT dispozicija.sumarija_id
                    FROM dispozicija
                    WHERE dispozicija.id = otprema.dispozicija_id
                )
                WHERE sumarija_id IS NULL
                """
            )
            conn.execute("DROP INDEX IF EXISTS ux_otprema_broj_popratnice")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_otprema_broj_popratnice "
                "ON otprema(sumarija_id, upper(trim(broj_popratnice)))"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_otprema_sumarija "
                "ON otprema(sumarija_id, datum)"
            )

            red = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ugovor'"
            ).fetchone()
            if red is not None and "kolicina_ugovorena > 0" in (red["sql"] or ""):
                match = re.search(
                    r"CREATE TABLE IF NOT EXISTS ugovor \(.*?\n\);", ddl, re.S
                )
                if match is None:
                    raise RuntimeError("Nije moguće pronaći DDL za tablicu ugovor.")
                ddl_novi = match.group(0).replace(
                    "CREATE TABLE IF NOT EXISTS ugovor", "CREATE TABLE ugovor_novi", 1
                )
                stupci_ugovora = {
                    redak["name"] for redak in conn.execute("PRAGMA table_info(ugovor)")
                }
                redoslijed = (
                    "id", "godina", "kupac_id", "vrsta_id", "klasa_id", "tip",
                    "kolicina_ugovorena", "napomena", "seed_key",
                )
                kopirani = [stupac for stupac in redoslijed if stupac in stupci_ugovora]
                popis = ", ".join(kopirani)
                conn.execute("DROP INDEX IF EXISTS ux_ugovor_kljuc")
                conn.execute("DROP INDEX IF EXISTS ix_ugovor_kupac")
                conn.execute("DROP TABLE IF EXISTS ugovor_novi")
                conn.execute(ddl_novi)
                conn.execute(
                    f"INSERT INTO ugovor_novi ({popis}) SELECT {popis} FROM ugovor"
                )
                conn.execute("DROP TABLE ugovor")
                conn.execute("ALTER TABLE ugovor_novi RENAME TO ugovor")
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_ugovor_kljuc "
                    "ON ugovor(godina, kupac_id, vrsta_id, klasa_id, tip)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_ugovor_kupac ON ugovor(kupac_id)"
                )
    finally:
        conn.execute(f"PRAGMA foreign_keys = {strani_kljucevi}")


# Kad god se mijenja shema, povećaj SCHEMA_VERZIJA i dodaj odgovarajuću
# funkciju u MIGRACIJE. Postojeće baze se migriraju inkrementalno.
MIGRACIJE = {
    1: _migracija_1,
    2: _migracija_2,
    3: _migracija_3,
}


def init_schema() -> None:
    with connect() as conn:
        verzija = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if verzija >= SCHEMA_VERZIJA:
            return
        if _ima_tablica(conn):
            napravi_backup(conn)
        for ciljna in range(verzija + 1, SCHEMA_VERZIJA + 1):
            MIGRACIJE[ciljna](conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERZIJA}")
        conn.commit()


def is_lock_error(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def fetch_all(sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    with connect() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def fetch_one(sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None


def count_rows(table: str, where: str = "", params: Sequence[Any] = ()) -> int:
    sql = f"SELECT COUNT(*) AS broj FROM {table}"
    if where:
        sql += f" WHERE {where}"
    with connect() as conn:
        return int(conn.execute(sql, params).fetchone()["broj"])

