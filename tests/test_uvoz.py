from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.uvoz import uvozi_kupce_i_ugovore

EXCEL = (
    Path(__file__).resolve().parents[1]
    / "instance"
    / "uvoz"
    / "V1_Komercijala_TABLICA_2026.xlsx"
)


def preskoci_bez_excela() -> None:
    if not EXCEL.exists():
        pytest.skip("Excel datoteka nije uključena u čisti repozitorij")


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


def test_uvoz_kupaca_i_ugovora_iz_oba_lista(client: TestClient, env_db: Path) -> None:
    preskoci_bez_excela()
    rezultat = uvozi_kupce_i_ugovore(EXCEL, "test.xlsx")

    assert rezultat["novi_kupci"] > 0
    assert rezultat["novi_ugovori"] > 0

    with db.connect() as conn:
        tipovi = {red["tip"] for red in conn.execute("SELECT DISTINCT tip FROM ugovor")}
        klase = {red["kod"] for red in conn.execute("SELECT kod FROM klasa")}
        sifarnik_vrste = {red["kod"] for red in conn.execute("SELECT kod FROM vrsta")}
        ugovorene_klase = {
            red["kod"]
            for red in conn.execute(
                "SELECT DISTINCT k.kod FROM ugovor u JOIN klasa k ON k.id = u.klasa_id"
            )
        }
        ugovorene_vrste = {
            red["kod"]
            for red in conn.execute(
                "SELECT DISTINCT v.kod FROM ugovor u JOIN vrsta v ON v.id = u.vrsta_id"
            )
        }

    assert tipovi == {"TR", "PR"}
    assert {"I-III", "F-III", "DDP", "DDP BOR"} <= klase
    assert ugovorene_klase <= klase
    assert {
        "BUKVA",
        "BUKVA / GRAB",
        "JELA",
        "JELA / SMREKA",
        "BOR",
        "OTB",
        "G.JAVOR",
        "CER",
        "O.GRAB",
        "H.KITNJAK",
        "OC",
        "smreka",
        "ARIŠ",
        "Mliječ",
    } <= sifarnik_vrste
    assert {
        "BUKVA",
        "JELA / SMREKA",
        "BOR",
        "OTB",
        "OC",
        "BUKVA / GRAB",
    } <= ugovorene_vrste
    assert ugovorene_vrste <= sifarnik_vrste
    assert "STD" not in ugovorene_klase


def test_uvoz_je_idempotentan(client: TestClient, env_db: Path) -> None:
    preskoci_bez_excela()
    prvi = uvozi_kupce_i_ugovore(EXCEL, "test.xlsx")
    drugi = uvozi_kupce_i_ugovore(EXCEL, "test.xlsx")

    assert drugi["novi_kupci"] == 0
    assert drugi["novi_ugovori"] == 0
    assert drugi["postojeci_ugovori"] == prvi["novi_ugovori"]

    with db.connect() as conn:
        broj_ugovora = conn.execute("SELECT COUNT(*) FROM ugovor").fetchone()[0]
        broj_kupaca = conn.execute("SELECT COUNT(*) FROM kupac").fetchone()[0]
        duplikati = conn.execute(
            """
            SELECT COUNT(*) FROM (
              SELECT godina, kupac_id, vrsta_id, klasa_id, tip
              FROM ugovor
              GROUP BY godina, kupac_id, vrsta_id, klasa_id, tip
              HAVING COUNT(*) > 1
            )
            """
        ).fetchone()[0]

    assert broj_ugovora == prvi["novi_ugovori"]
    assert broj_kupaca == prvi["novi_kupci"]
    assert duplikati == 0


def test_uvoz_preko_web_forme(client: TestClient, env_db: Path) -> None:
    preskoci_bez_excela()
    odgovor = client.post(
        "/radni/uvoz",
        files={
            "datoteka": (
                "V1_Komercijala_TABLICA_2026.xlsx",
                EXCEL.read_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        follow_redirects=False,
    )

    assert odgovor.status_code == 303, odgovor.text
    assert "/radni?poruka=" in odgovor.headers["location"]

    with db.connect() as conn:
        broj = conn.execute("SELECT COUNT(*) FROM ugovor").fetchone()[0]
        uvoz = conn.execute(
            "SELECT status FROM uvoz_csv ORDER BY id DESC LIMIT 1"
        ).fetchone()

    assert broj > 0
    assert uvoz is not None
    assert uvoz["status"] == "uvažen"


def test_uvoz_odbija_neispravnu_datoteku(client: TestClient, env_db: Path) -> None:
    odgovor = client.post(
        "/radni/uvoz",
        files={"datoteka": ("test.txt", b"nije excel", "text/plain")},
        follow_redirects=False,
    )

    assert odgovor.status_code == 400
    assert "Excel" in odgovor.text
