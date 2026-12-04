from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
import warnings
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import auth, db
from app.main import app
from app.seed import KLASE, VRSTE, seed_database

PROJECT_ROOT = Path(__file__).resolve().parents[1]

TABLICE_FAZE_1 = {
    "sumarija",
    "vrsta",
    "klasa",
    "vrsta_klasa",
    "kupac",
    "korisnik",
    "ugovor",
    "dispozicija",
    "otprema",
    "stop_potvrda",
    "audit",
    "uvoz_csv",
}


@pytest.fixture
def env_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    putanja = tmp_path / "dispozicije.db"
    monkeypatch.setenv("DISPOZICIJE_DB", str(putanja))
    return putanja


@pytest.fixture
def client(env_db: Path):
    with TestClient(app) as klijent:
        prijava = klijent.post(
            "/prijava", data={"kod": "ADM", "pin": "1234"}, follow_redirects=False
        )
        assert prijava.status_code == 303, prijava.text
        yield klijent


@pytest.fixture
def gost(env_db: Path):
    with TestClient(app) as klijent:
        yield klijent


def _id_prema_seed_key(seed_key: str) -> int:
    for tablica in ("sumarija", "vrsta", "klasa", "vrsta_klasa", "korisnik"):
        red = db.fetch_one(f"SELECT id FROM {tablica} WHERE seed_key = ?", (seed_key,))
        if red is not None:
            return int(red["id"])
    raise AssertionError(f"Nema seed_key {seed_key}")


def _id_vrsta_klasa(vrsta_key: str, klasa_key: str, tip: str) -> int:
    red = db.fetch_one(
        "SELECT id FROM vrsta_klasa WHERE seed_key = ?",
        (f"vrsta_klasa:{vrsta_key.removeprefix('vrsta:')}:{klasa_key.removeprefix('klasa:')}:{tip}",),
    )
    assert red is not None
    return int(red["id"])


def _novi_kupac(conn: sqlite3.Connection, naziv: str = "Kupac", oib: str | None = "100") -> int:
    cursor = conn.execute(
        "INSERT INTO kupac (naziv, oib, blokiran) VALUES (?, ?, 0)", (naziv, oib)
    )
    return int(cursor.lastrowid)


def _nova_dispozicija(
    conn: sqlite3.Connection,
    kupac_id: int,
    broj: str = "D-1",
    kolicina: float = 10.0,
) -> int:
    cursor = conn.execute(
        "INSERT INTO dispozicija "
        "(broj, godina, sumarija_id, kupac_id, vrsta_id, klasa_id, tip, "
        "kolicina, datum_izdavanja) "
        "VALUES (?, 2026, ?, ?, ?, ?, 'TR', ?, '2026-01-15')",
        (
            broj,
            _id_prema_seed_key("sumarija:JA"),
            kupac_id,
            _id_prema_seed_key("vrsta:BUKVA"),
            _id_prema_seed_key("klasa:I-III"),
            kolicina,
        ),
    )
    return int(cursor.lastrowid)


def test_prvo_pokretanje_kreira_bazu_i_tablice(env_db: Path) -> None:
    assert not env_db.exists()
    seed_database()
    assert env_db.exists()

    nazivi_tablica = {
        red["name"]
        for red in db.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert TABLICE_FAZE_1 <= nazivi_tablica
    assert "utovar" not in nazivi_tablica
    assert "blokada" not in nazivi_tablica

    stupci = {red["name"] for red in db.fetch_all("PRAGMA table_info(dispozicija)")}
    assert "utovar_id" not in stupci


def test_seed_je_idempotentan_i_ne_brise_rucne_redove(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            _novi_kupac(conn, "Ručno dodan kupac", "777")

    seed_database()

    assert db.count_rows("sumarija") == 5
    assert db.count_rows("kupac") == 1
    assert db.fetch_one("SELECT naziv FROM kupac")["naziv"] == "Ručno dodan kupac"


def test_preimenovan_kod_sumarije_ne_duplicira_se(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute(
                "UPDATE sumarija SET kod = 'JA-RUCNI' WHERE seed_key = 'sumarija:JA'"
            )

    seed_database()

    assert db.count_rows("sumarija") == 5
    assert db.count_rows("sumarija", "seed_key = ?", ("sumarija:JA",)) == 1
    assert db.fetch_one("SELECT naziv FROM sumarija WHERE seed_key = 'sumarija:JA'")["naziv"] == "Drežnica"


def test_dispozicija_bez_sumarije_odbijena(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            kupac_id = _novi_kupac(conn)
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO dispozicija "
                    "(broj, godina, sumarija_id, kupac_id, vrsta_id, klasa_id, tip, "
                    "kolicina, datum_izdavanja) "
                    "VALUES (?, 2026, ?, ?, ?, ?, 'TR', ?, '2026-01-15')",
                    (
                        "D-BEZ-SUMARIJE",
                        None,
                        kupac_id,
                        _id_prema_seed_key("vrsta:BUKVA"),
                        _id_prema_seed_key("klasa:I-III"),
                        1.0,
                    ),
                )


def test_duplicirani_kod_sumarije_odbijen(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO sumarija (kod, naziv) VALUES ('JA', 'Duplikat')"
                )


def test_novi_kupac_preko_weba(client: TestClient) -> None:
    odgovor = client.post(
        "/registri/kupci/novo",
        data={
            "naziv": "Novi kupac",
            "oib": "12345678901",
            "napomena": "test",
            "blokiran": "0",
            "blokada_razlog": "",
            "blokada_od": "",
            "blokada_do": "",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 303

    kupac = db.fetch_one("SELECT naziv, oib FROM kupac WHERE oib = ?", ("12345678901",))
    assert kupac is not None
    assert kupac["naziv"] == "Novi kupac"
    assert "Novi kupac" in client.get("/registri").text


def test_prazan_naziv_netekstualno_polje_i_checkbox_odbijeni(client: TestClient) -> None:
    odgovor = client.post(
        "/registri/kupci/novo",
        data={
            "naziv": "   ",
            "oib": "111",
            "blokiran": "0",
            "blokada_razlog": "",
            "blokada_od": "",
            "blokada_do": "",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "obavezan" in odgovor.text

    odgovor = client.post(
        "/registri/kupci/novo",
        data={
            "oib": "222",
            "blokiran": "0",
            "blokada_razlog": "",
            "blokada_od": "",
            "blokada_do": "",
        },
        files={"naziv": ("podatak.txt", b"nesto", "text/plain")},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "tekstno polje" in odgovor.text

    odgovor = client.post(
        "/registri/sumarije/novo",
        data={"kod": "ZZ", "naziv": "Zadnja", "aktivan": "nepoznato"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "nepoznatu" in odgovor.text
    assert db.count_rows("sumarija") == 5


def test_izmjena_sumarije_i_nepostojeci_id(client: TestClient) -> None:
    sumarija_id = _id_prema_seed_key("sumarija:JD")
    odgovor = client.post(
        f"/registri/sumarije/{sumarija_id}/izmijeni",
        data={"kod": "JD", "naziv": "Ogulin izmijenjen", "aktivan": "1"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 303
    assert db.fetch_one("SELECT naziv FROM sumarija WHERE id = ?", (sumarija_id,))["naziv"] == "Ogulin izmijenjen"
    assert "Ogulin izmijenjen" in client.get("/registri").text

    odgovor = client.post(
        "/registri/sumarije/99999/izmijeni",
        data={"kod": "XX", "naziv": "Nema", "aktivan": "1"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 404


def test_get_registri_prikazuje_sest_sifarnika(client: TestClient) -> None:
    odgovor = client.get("/registri")
    assert odgovor.status_code == 200
    tekst = odgovor.text

    for naziv in ("Drežnica", "Jasenak", "Josipdol", "Ogulin", "Saborsko-Plaški"):
        assert naziv in tekst
    for kod in ("BUKVA", "BUKVA / GRAB", "JELA", "JELA / SMREKA", "BOR", "OTB", "O.GRAB", "G.JAVOR"):
        assert kod in tekst
    for kod in ("F-III", "F-II", "I-III", "I-II", "DDP JELA SMREKA", "DDP"):
        assert f"{kod} — {kod}" in tekst

    for kljuc in ("sumarije", "vrste", "klase", "vrsta_klasa", "kupci", "korisnici"):
        assert f'id="reg-{kljuc}"' in tekst
        assert f'id="obrazak-{kljuc}-novi"' in tekst
    for kljuc in ("ugovori", "dispozicije", "otpreme", "blokade"):
        assert f'id="reg-{kljuc}"' not in tekst

    assert "Broj zapisa: 5" in tekst
    assert "Šumarija Drežnica" in tekst
    assert "Komercijala" in tekst
    assert "Voditelj" in tekst


def test_registri_bez_prijave_preusmjerava_na_prijavu(gost: TestClient) -> None:
    odgovor = gost.get("/registri", follow_redirects=False)
    assert odgovor.status_code == 303
    assert odgovor.headers["location"] == "/prijava"


def test_registri_bez_prijave_ne_pise_u_bazu(gost: TestClient) -> None:
    odgovor = gost.post(
        "/registri/kupci/novo",
        data={"naziv": "Neprijavljeni kupac", "oib": "999", "blokiran": "0"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 303
    assert odgovor.headers["location"] == "/prijava"
    assert db.fetch_one("SELECT id FROM kupac WHERE oib = ?", ("999",)) is None


def test_registri_nisu_dostupni_nedadminu(client: TestClient) -> None:
    client.post("/odjava", follow_redirects=False)
    prijava = client.post(
        "/prijava", data={"kod": "KOM", "pin": "1234"}, follow_redirects=False
    )
    assert prijava.status_code == 303, prijava.text

    assert client.get("/registri", follow_redirects=False).status_code == 403
    odgovor = client.post(
        "/registri/kupci/novo",
        data={"naziv": "Komercijalni kupac", "oib": "888", "blokiran": "0"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 403
    assert db.fetch_one("SELECT id FROM kupac WHERE oib = ?", ("888",)) is None


def test_pokretanje_bez_tajne_odbija_se() -> None:
    okruzenje = dict(os.environ)
    okruzenje.pop("DISPOZICIJE_TAJNA", None)
    proces = subprocess.run(
        [sys.executable, "-c", "import app.auth"],
        cwd=PROJECT_ROOT,
        env=okruzenje,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proces.returncode != 0
    assert "DISPOZICIJE_TAJNA" in proces.stderr


def test_token_istice_nakon_dvanest_sati(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.get("/radni", follow_redirects=False).status_code == 200
    trenutno = auth._sada()
    monkeypatch.setattr(auth, "_sada", lambda: trenutno + auth.TOKEN_TRAJANJE + 1)
    odgovor = client.get("/radni", follow_redirects=False)
    assert odgovor.status_code == 303
    assert odgovor.headers["location"].startswith("/prijava")


def test_podmetnuti_token_je_odbijen(client: TestClient) -> None:
    client.cookies.set(auth.SESSION_COOKIE, "1.9999999999.deadbeef")
    odgovor = client.get("/radni", follow_redirects=False)
    assert odgovor.status_code == 303
    assert odgovor.headers["location"].startswith("/prijava")


def test_prijava_ima_csrf_token(gost: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPOZICIJE_CSRF", "1")
    odgovor = gost.get("/prijava")
    token = gost.cookies.get(auth.CSRF_COOKIE)
    assert token
    assert f'name="csrf" value="{token}"' in odgovor.text


def test_prijava_bez_csrf_je_odbijena(gost: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPOZICIJE_CSRF", "1")
    gost.get("/prijava")
    odgovor = gost.post(
        "/prijava", data={"kod": "ADM", "pin": "1234"}, follow_redirects=False
    )
    assert odgovor.status_code == 403
    assert "CSRF" in odgovor.text


def test_prijava_s_csrf_radi(gost: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPOZICIJE_CSRF", "1")
    gost.get("/prijava")
    token = gost.cookies.get(auth.CSRF_COOKIE)
    odgovor = gost.post(
        "/prijava",
        data={"kod": "ADM", "pin": "1234", "csrf": token},
        follow_redirects=False,
    )
    assert odgovor.status_code == 303


def test_registri_post_bez_csrf_je_odbijen(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISPOZICIJE_CSRF", "1")
    stranica = client.get("/registri")
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert f'name="csrf" value="{token}"' in stranica.text
    podaci = {"naziv": "CSRF kupac", "oib": "777", "blokiran": "0"}

    bez_tokena = client.post(
        "/registri/kupci/novo", data=podaci, follow_redirects=False
    )
    assert bez_tokena.status_code == 403
    assert db.fetch_one("SELECT id FROM kupac WHERE oib = ?", ("777",)) is None

    sa_tokenom = client.post(
        "/registri/kupci/novo",
        data={**podaci, "csrf": token},
        follow_redirects=False,
    )
    assert sa_tokenom.status_code == 303
    assert db.fetch_one("SELECT id FROM kupac WHERE oib = ?", ("777",)) is not None


def test_odjava_bez_csrf_je_odbijena(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISPOZICIJE_CSRF", "1")
    odgovor = client.post("/odjava", follow_redirects=False)
    assert odgovor.status_code == 403


def test_radni_post_bez_csrf_je_odbijen(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISPOZICIJE_CSRF", "1")
    odgovor = client.post("/radni/blokade/1/odblokiraj", follow_redirects=False)
    assert odgovor.status_code == 403


def test_health(client: TestClient) -> None:
    odgovor = client.get("/health")
    assert odgovor.status_code == 200
    assert odgovor.json() == {"status": "ok"}


def test_nema_crud_ruta_za_radne_tablice(client: TestClient) -> None:
    for kljuc in ("ugovori", "dispozicije", "otpreme", "blokade"):
        odgovor = client.post(f"/registri/{kljuc}/novo", data={}, follow_redirects=False)
        assert odgovor.status_code == 404


def test_seed_cli_ispis(env_db: Path) -> None:
    okruzenje = dict(os.environ)
    okruzenje["DISPOZICIJE_DB"] = str(env_db)
    okruzenje["PYTHONIOENCODING"] = "utf-8"
    proces = subprocess.run(
        [sys.executable, "-m", "app.seed"],
        cwd=PROJECT_ROOT,
        env=okruzenje,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proces.returncode == 0, proces.stderr
    assert proces.stdout.strip() == (
        "OK: shema spremna; 5 šumarija; 21 vrsta; 13 klasa; 546 kombinacija; 8 korisnika"
    )


def test_korisnik_komercijala_sa_sumarijom_odbijen(env_db: Path) -> None:
    seed_database()
    sumarija_id = _id_prema_seed_key("sumarija:JA")
    with db.connect() as conn:
        with db.transaction(conn):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO korisnik (ime, uloga, sumarija_id) VALUES (?, ?, ?)",
                    ("Krivi korisnik", "komercijala", sumarija_id),
                )


def test_korisnik_sumarija_bez_sumarije_odbijen_preko_weba(client: TestClient) -> None:
    odgovor = client.post(
        "/registri/korisnici/novo",
        data={
            "ime": "Krivi šumar",
            "kod": "KRIVI",
            "pin": "1234",
            "uloga": "sumarija",
            "sumarija_id": "",
            "aktivan": "1",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "mora imati šumariju" in odgovor.text


def test_iso_datum_otpreme_odbijen(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            kupac_id = _novi_kupac(conn)
            dispozicija_id = _nova_dispozicija(conn, kupac_id)
            sumarija_id = conn.execute(
                "SELECT sumarija_id FROM dispozicija WHERE id = ?", (dispozicija_id,)
            ).fetchone()["sumarija_id"]
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO otprema "
                    "(broj_popratnice, sumarija_id, dispozicija_id, datum, kolicina, ponistena) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    ("P-1", sumarija_id, dispozicija_id, "proizvoljan tekst", 1.0),
                )


def test_jedna_popratnica_je_jedinstvena(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            kupac_id = _novi_kupac(conn)
            dispozicija_id = _nova_dispozicija(conn, kupac_id)
            sumarija_id = conn.execute(
                "SELECT sumarija_id FROM dispozicija WHERE id = ?", (dispozicija_id,)
            ).fetchone()["sumarija_id"]
            conn.execute(
                "INSERT INTO otprema "
                "(broj_popratnice, sumarija_id, dispozicija_id, datum, kolicina, ponistena) "
                "VALUES (?, ?, ?, ?, ?, 0)",
                ("P-ISTI", sumarija_id, dispozicija_id, "2026-01-16", 1.0),
            )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO otprema "
                    "(broj_popratnice, sumarija_id, dispozicija_id, datum, kolicina, ponistena) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (" p-isti ", sumarija_id, dispozicija_id, "2026-01-17", 2.0),
                )


def test_nepostojeca_vrsta_klasa_kombinacija_dozvoljena_kod_dispozicije(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            vrsta_id = _id_prema_seed_key("vrsta:BUKVA")
            klasa_id = _id_prema_seed_key("klasa:I-III")
            conn.execute(
                "DELETE FROM vrsta_klasa WHERE vrsta_id = ? AND klasa_id = ? AND tip = 'TR'",
                (vrsta_id, klasa_id),
            )
            kupac_id = _novi_kupac(conn)
            conn.execute(
                "INSERT INTO dispozicija "
                "(broj, godina, sumarija_id, kupac_id, vrsta_id, klasa_id, tip, "
                "kolicina, datum_izdavanja) "
                "VALUES (?, 2026, ?, ?, ?, ?, 'TR', ?, '2026-01-15')",
                (
                    "D-LOSA-KOMBINACIJA",
                    _id_prema_seed_key("sumarija:JA"),
                    kupac_id,
                    vrsta_id,
                    klasa_id,
                    1.0,
                ),
            )


def test_deaktivirana_vrsta_ostaje_odabrana_i_spremanje_je_ne_mijenja(client: TestClient) -> None:
    seed_database()
    vrsta_id = _id_prema_seed_key("vrsta:BUKVA")
    druga_vrsta_id = _id_prema_seed_key("vrsta:O_GRAB")
    klasa_id = _id_prema_seed_key("klasa:I-III")
    red_id = _id_vrsta_klasa("vrsta:BUKVA", "klasa:I-III", "TR")

    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute("UPDATE vrsta SET aktivan = 0 WHERE id IN (?, ?)", (vrsta_id, druga_vrsta_id))

    stranica = client.get("/registri").text
    assert re.search(
        rf'<option value="{vrsta_id}" selected>BUKVA — BUKVA</option>', stranica
    ) is not None

    podaci = {
        "vrsta_id": str(vrsta_id),
        "klasa_id": str(klasa_id),
        "tip": "TR",
        "aktivan": "1",
    }
    odgovor = client.post(
        f"/registri/vrsta_klasa/{red_id}/izmijeni", data=podaci, follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text
    assert db.fetch_one("SELECT vrsta_id FROM vrsta_klasa WHERE id = ?", (red_id,))["vrsta_id"] == vrsta_id

    odgovor = client.post(
        f"/registri/vrsta_klasa/{red_id}/izmijeni",
        data={**podaci, "vrsta_id": str(druga_vrsta_id)},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "nije dostupan" in odgovor.text


def test_novi_obrazak_ima_aktivan_kvacak(client: TestClient) -> None:
    stranica = client.get("/registri").text
    assert re.search(r'id="obrazak-sumarije-novi-aktivan"[^>]*checked', stranica) is not None
    assert re.search(r'id="obrazak-kupci-novi-blokiran"[^>]*checked', stranica) is None


def test_duplicirani_oib_odbijen(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            _novi_kupac(conn, "Prvi kupac", "OIB-1")
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO kupac (naziv, oib, blokiran) VALUES (?, ?, 0)",
                    ("Drugi kupac", "OIB-1"),
                )


def test_seed_markeri_i_brojevi(env_db: Path) -> None:
    seed_database()
    assert db.count_rows("sumarija") == 5
    assert db.count_rows("vrsta") == 21
    assert db.count_rows("klasa") == 13
    assert db.count_rows("vrsta_klasa") == 546
    assert db.count_rows("korisnik") == 8
    assert db.fetch_one("SELECT naziv FROM sumarija WHERE seed_key = 'sumarija:JD'")["naziv"] == "Ogulin"
    assert db.fetch_one("SELECT kod FROM vrsta WHERE seed_key = 'vrsta:JELA_SMREKA'")["kod"] == "JELA / SMREKA"
    assert db.fetch_one("SELECT kod FROM klasa WHERE seed_key = 'klasa:F-III'")["kod"] == "F-III"
    assert db.fetch_one("SELECT uloga FROM korisnik WHERE seed_key = 'korisnik:voditelj'")["uloga"] == "voditelj"
    assert db.fetch_one("SELECT seed_key FROM vrsta_klasa LIMIT 1")["seed_key"].startswith("vrsta_klasa:")


def test_sifarnici_dolaze_iz_staro_mp_f_i_j() -> None:
    putanja = (
        PROJECT_ROOT
        / "instance"
        / "uvoz"
        / "V1_Komercijala_TABLICA_2026.xlsx"
    )
    if not putanja.exists():
        pytest.skip("Excel datoteka nije uključena u čisti repozitorij")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        workbook = load_workbook(putanja, read_only=True, data_only=True)
    worksheet = workbook["Staro_MP"]

    def jedinstveni(stupac: int) -> list[str]:
        rezultat: list[str] = []
        for redak in range(2, worksheet.max_row + 1):
            vrijednost = worksheet.cell(redak, stupac).value
            if vrijednost is None:
                continue
            tekst = " ".join(str(vrijednost).split())
            if tekst and tekst not in rezultat:
                rezultat.append(tekst)
        return rezultat

    assert [kod for kod, _, _ in KLASE] == jedinstveni(6)
    assert [kod for kod, _, _ in VRSTE] == jedinstveni(10)


def test_zastavice_i_konacne_kolicine(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO kupac (naziv, oib, blokiran) VALUES (?, ?, 2)",
                    ("Kriva zastavica", "200"),
                )
            kupac_id = _novi_kupac(conn, "Kupac za količinu", "201")
            with pytest.raises(sqlite3.IntegrityError):
                _nova_dispozicija(conn, kupac_id, broj="D-BESKONACNO", kolicina=float("inf"))


def test_neprazan_tekst(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO sumarija (kod, naziv) VALUES ('ZZ', '   ')"
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO sumarija (kod, naziv) VALUES ('  ', 'Prazan kod')"
                )


def test_kupac_blokada_datumi_i_razlog(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO kupac (naziv, oib, blokiran, blokada_razlog, blokada_od, blokada_do) "
                    "VALUES (?, ?, 1, ?, ?, ?)",
                    ("Krivi datum", "400", "Razlog", "proizvoljan tekst", "2026-02-01"),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO kupac (naziv, oib, blokiran, blokada_razlog, blokada_od, blokada_do) "
                    "VALUES (?, ?, 1, ?, ?, ?)",
                    ("Krivi redoslijed", "401", "Razlog", "2026-02-02", "2026-02-01"),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO kupac (naziv, oib, blokiran) VALUES (?, ?, 1)",
                    ("Bez razloga", "402"),
                )


def test_kupac_blokiran_bez_podataka_odbijen_preko_weba(client: TestClient) -> None:
    odgovor = client.post(
        "/registri/kupci/novo",
        data={
            "naziv": "Blokirani kupac",
            "oib": "500",
            "napomena": "",
            "blokiran": "1",
            "blokada_razlog": "",
            "blokada_od": "2026-01-01",
            "blokada_do": "2026-01-31",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Razlog blokade" in odgovor.text


def test_seed_retry_i_razlikovanje_db_gresaka(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pozivi: list[int] = []
    izvorni = db.transaction

    @contextmanager
    def nestabilna_transakcija(conn: sqlite3.Connection):
        pozivi.append(1)
        if len(pozivi) == 1:
            raise sqlite3.OperationalError("database is locked")
        with izvorni(conn):
            yield

    monkeypatch.setattr(db, "transaction", nestabilna_transakcija)
    seed_database()
    assert len(pozivi) >= 2

    @contextmanager
    def zakljucana_transakcija(conn: sqlite3.Connection):
        raise sqlite3.OperationalError("database is locked")
        yield

    monkeypatch.setattr(db, "transaction", zakljucana_transakcija)
    odgovor = client.post(
        "/registri/sumarije/novo",
        data={"kod": "ZZ", "naziv": "Zaključano", "aktivan": "1"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 503

    @contextmanager
    def ostala_greska(conn: sqlite3.Connection):
        raise sqlite3.OperationalError("no such column: nepostoji")
        yield

    monkeypatch.setattr(db, "transaction", ostala_greska)
    odgovor = client.post(
        "/registri/sumarije/novo",
        data={"kod": "ZY", "naziv": "Druga greška", "aktivan": "1"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 500
    assert "Baza je zauzeta" not in odgovor.text


def test_brisanje_fk_rollback_i_404(client: TestClient) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            kupac_id = _novi_kupac(conn, "Kupac za brisanje", "300")
            dispozicija_id = _nova_dispozicija(conn, kupac_id, broj="D-ZA-BRISANJE")

    odgovor = client.post(f"/registri/kupci/{kupac_id}/obrisi", follow_redirects=False)
    assert odgovor.status_code == 400
    assert db.fetch_one("SELECT id FROM kupac WHERE id = ?", (kupac_id,)) is not None

    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute("DELETE FROM dispozicija WHERE id = ?", (dispozicija_id,))
    odgovor = client.post(f"/registri/kupci/{kupac_id}/obrisi", follow_redirects=False)
    assert odgovor.status_code == 303
    assert db.fetch_one("SELECT id FROM kupac WHERE id = ?", (kupac_id,)) is None

    odgovor = client.post(f"/registri/kupci/{kupac_id}/obrisi", follow_redirects=False)
    assert odgovor.status_code == 404


def test_startup_db_greska_status(env_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def zakljucan_seed() -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("app.main.seed_database", zakljucan_seed)
    try:
        with TestClient(app) as klijent:
            assert klijent.get("/health").status_code == 503
            assert klijent.get("/registri").status_code == 503
    finally:
        app.state.db_greska = None

    def neispravan_seed() -> None:
        raise sqlite3.OperationalError("no such column: nepostoji")

    monkeypatch.setattr("app.main.seed_database", neispravan_seed)
    try:
        with TestClient(app) as klijent:
            assert klijent.get("/health").status_code == 500
            assert klijent.get("/registri").status_code == 500
    finally:
        app.state.db_greska = None


def test_seed_retry_inicijalizacije_sheme(
    env_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pozivi: list[int] = []
    izvorni = db.init_schema

    def nestabilna_inicijalizacija() -> None:
        pozivi.append(1)
        if len(pozivi) == 1:
            raise sqlite3.OperationalError("database is locked")
        izvorni()

    monkeypatch.setattr(db, "init_schema", nestabilna_inicijalizacija)
    seed_database()
    assert len(pozivi) == 2


def test_duplicirana_vrsta_klasa_kombinacija_odbijena_preko_weba(client: TestClient) -> None:
    vrsta_id = _id_prema_seed_key("vrsta:BUKVA")
    klasa_id = _id_prema_seed_key("klasa:I-III")
    odgovor = client.post(
        "/registri/vrsta_klasa/novo",
        data={"vrsta_id": str(vrsta_id), "klasa_id": str(klasa_id), "tip": "TR", "aktivan": "1"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "već postoji" in odgovor.text
    assert db.count_rows("vrsta_klasa") == 546


def test_duplicirani_oib_ima_razumljivu_poruku(client: TestClient) -> None:
    podaci = {
        "naziv": "Prvi kupac",
        "oib": "OIB-DBL",
        "napomena": "",
        "blokiran": "0",
        "blokada_razlog": "",
        "blokada_od": "",
        "blokada_do": "",
    }
    assert client.post("/registri/kupci/novo", data=podaci, follow_redirects=False).status_code == 303
    odgovor = client.post(
        "/registri/kupci/novo",
        data={**podaci, "naziv": "Drugi kupac"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Kupac s tim OIB-om već postoji." in odgovor.text
    assert db.count_rows("kupac") == 1


def test_validation_error_zadrzava_unesene_vrijednosti(client: TestClient) -> None:
    odgovor = client.post(
        "/registri/sumarije/novo",
        data={"kod": "ZZ", "naziv": "   ", "aktivan": "1"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert re.search(
        r'id="obrazak-sumarije-novi-kod"[^>]*value="ZZ"', odgovor.text
    ) is not None
    assert db.count_rows("sumarija") == 5


def test_seed_odbija_nevalidan_broj_pokusaja(env_db: Path) -> None:
    with pytest.raises(ValueError, match="pozitivan"):
        seed_database(max_pokusaja=0)


def test_seed_pripisuje_seed_key_rucnom_redu_sa_sifrom(env_db: Path) -> None:
    seed_database()
    vrsta_id = _id_prema_seed_key("vrsta:BUKVA")
    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute("DELETE FROM vrsta_klasa WHERE vrsta_id = ?", (vrsta_id,))
            conn.execute("DELETE FROM vrsta WHERE id = ?", (vrsta_id,))
            conn.execute(
                "INSERT INTO vrsta (kod, naziv, aktivan) VALUES (?, ?, 1)",
                ("BUKVA", "Ručno ime"),
            )

    seed_database()

    assert db.count_rows("vrsta") == 21
    assert db.count_rows("vrsta_klasa") == 546
    red = db.fetch_one("SELECT naziv, seed_key FROM vrsta WHERE kod = ?", ("BUKVA",))
    assert red["naziv"] == "Ručno ime"
    assert red["seed_key"] == "vrsta:BUKVA"


def test_kupac_blokada_moze_biti_bez_datuma_do(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        with db.transaction(conn):
            cur = conn.execute(
                """
                INSERT INTO kupac (naziv, oib, blokiran, blokada_razlog, blokada_od)
                VALUES (?, ?, 1, ?, ?)
                """,
                ("Čeka plaćanje", "600", "Dok ne plati račun", "2026-01-01"),
            )
            kupac_id = int(cur.lastrowid)

    red = db.fetch_one("SELECT blokada_do FROM kupac WHERE id = ?", (kupac_id,))
    assert red is not None
    assert red["blokada_do"] is None


def test_migracija_stare_blokade_omogucuje_prazan_datum_do(env_db: Path) -> None:
    schema = db.SCHEMA_PATH.read_text(encoding="utf-8")
    stari_schema = schema.replace(
        "            AND (blokada_do IS NULL OR blokada_do >= blokada_od)",
        "            AND blokada_do IS NOT NULL\n            AND blokada_do >= blokada_od",
    )
    assert stari_schema != schema

    with sqlite3.connect(env_db) as conn:
        conn.executescript(stari_schema)
        conn.execute(
            """
            INSERT INTO kupac (naziv, oib, blokiran, blokada_razlog, blokada_od, blokada_do)
            VALUES (?, ?, 1, ?, ?, ?)
            """,
            ("Stari blokirani", "601", "Dok ne plati", "2026-01-01", "2026-02-01"),
        )

    db.init_schema()

    with db.connect() as conn:
        red = conn.execute(
            "SELECT id, blokada_do FROM kupac WHERE oib = ?", ("601",)
        ).fetchone()
        assert red is not None
        assert red["blokada_do"] == "2026-02-01"
        with db.transaction(conn):
            conn.execute("UPDATE kupac SET blokada_do = NULL WHERE id = ?", (red["id"],))
        azurirano = conn.execute(
            "SELECT blokada_do FROM kupac WHERE id = ?", (red["id"],)
        ).fetchone()
    assert azurirano["blokada_do"] is None


def test_wal_je_ukljucen(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        rezim = conn.execute("PRAGMA journal_mode").fetchone()[0]
        sinhroni = conn.execute("PRAGMA synchronous").fetchone()[0]
    assert str(rezim).lower() == "wal"
    assert int(sinhroni) == 1


def test_user_version_se_postavlja(env_db: Path) -> None:
    seed_database()
    with db.connect() as conn:
        verzija = int(conn.execute("PRAGMA user_version").fetchone()[0])
    assert verzija == db.SCHEMA_VERZIJA


def test_svjeza_baza_ne_stvara_backup(
    env_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    direktorij = tmp_path / "backups"
    monkeypatch.setenv("DISPOZICIJE_BACKUP_DIR", str(direktorij))
    seed_database()
    assert list(direktorij.glob("dispozicije-*.db")) == []


def test_backup_prije_migracije(
    env_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    direktorij = tmp_path / "backups"
    monkeypatch.setenv("DISPOZICIJE_BACKUP_DIR", str(direktorij))

    with sqlite3.connect(env_db) as conn:
        conn.executescript(db.SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.execute("INSERT INTO sumarija (kod, naziv) VALUES ('OLD', 'Stara sumarija')")

    db.init_schema()

    datoteke = list(direktorij.glob("dispozicije-*.db"))
    assert len(datoteke) == 1
    with sqlite3.connect(datoteke[0]) as kopija:
        broj = kopija.execute(
            "SELECT COUNT(*) FROM sumarija WHERE kod = 'OLD'"
        ).fetchone()[0]
    assert broj == 1


def test_backup_retention(
    env_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    direktorij = tmp_path / "backups"
    monkeypatch.setenv("DISPOZICIJE_BACKUP_DIR", str(direktorij))
    monkeypatch.setenv("DISPOZICIJE_BACKUP_KOPIJA", "2")
    seed_database()

    with db.connect() as conn:
        for _ in range(4):
            db.napravi_backup(conn)

    assert len(list(direktorij.glob("dispozicije-*.db"))) == 2


INDEKSI_VERZIJE_2 = {
    "ix_ugovor_kupac",
    "ix_dispozicija_sumarija",
    "ix_dispozicija_ugovor",
    "ix_otprema_dispozicija",
    "ix_otprema_datum",
    "ix_audit_datum",
    "ix_audit_entitet",
}


def test_indeksi_za_filtre_postoje(env_db: Path) -> None:
    seed_database()
    nazivi = {
        red["name"]
        for red in db.fetch_all("SELECT name FROM sqlite_master WHERE type = 'index'")
    }
    assert INDEKSI_VERZIJE_2 <= nazivi


def test_migracija_s_verzije_1_dodaje_indekse(env_db: Path) -> None:
    conn = sqlite3.connect(env_db)
    try:
        conn.executescript(db.SCHEMA_PATH.read_text(encoding="utf-8"))
        for naziv in INDEKSI_VERZIJE_2:
            conn.execute(f"DROP INDEX IF EXISTS {naziv}")
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()

    db.init_schema()

    with db.connect() as conn:
        verzija = int(conn.execute("PRAGMA user_version").fetchone()[0])
        nazivi = {
            red["name"]
            for red in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
    assert verzija == db.SCHEMA_VERZIJA
    assert INDEKSI_VERZIJE_2 <= nazivi


def test_admin_mijenja_pin_korisnika(client: TestClient) -> None:
    kom = db.fetch_one("SELECT id FROM korisnik WHERE kod = 'KOM'")
    assert kom is not None

    odgovor = client.post(
        f"/registri/korisnici/{kom['id']}/izmijeni",
        data={
            "ime": "Komercijala",
            "kod": "KOM",
            "pin": "5678",
            "uloga": "komercijala",
            "sumarija_id": "",
            "aktivan": "1",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text

    with TestClient(app) as novi:
        novi_pin = novi.post(
            "/prijava", data={"kod": "KOM", "pin": "5678"}, follow_redirects=False
        )
        assert novi_pin.status_code == 303

    with TestClient(app) as stari:
        stari_pin = stari.post(
            "/prijava", data={"kod": "KOM", "pin": "1234"}, follow_redirects=False
        )
        assert stari_pin.status_code == 400
