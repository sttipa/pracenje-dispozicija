from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture
def env_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    putanja = tmp_path / "dispozicije.db"
    monkeypatch.setenv("DISPOZICIJE_DB", str(putanja))
    return putanja


@pytest.fixture
def gost(env_db: Path):
    with TestClient(app) as test_klijent:
        yield test_klijent


@pytest.fixture
def admin(env_db: Path):
    with TestClient(app) as test_klijent:
        prijava = test_klijent.post(
            "/prijava", data={"kod": "ADM", "pin": "1234"}, follow_redirects=False
        )
        assert prijava.status_code == 303, prijava.text
        yield test_klijent


def _id_korisnika(kod: str) -> int:
    red = db.fetch_one("SELECT id FROM korisnik WHERE kod = ?", (kod,))
    assert red is not None
    return int(red["id"])


def _dodaj(
    entitet: str = "ugovor",
    entitet_id: int = 1,
    radnja: str = "izmjena",
    opis: str | None = None,
    korisnik_id: int | None = None,
    datum: str = "2026-01-01",
) -> None:
    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO audit "
                "(entitet, entitet_id, radnja, opis, korisnik_id, datum) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (entitet, entitet_id, radnja, opis, korisnik_id, datum),
            )


def test_audit_zahtijeva_prijavu(gost: TestClient) -> None:
    odgovor = gost.get("/audit", follow_redirects=False)
    assert odgovor.status_code == 303
    assert odgovor.headers["location"] == "/prijava"


def test_audit_samo_admin(env_db: Path) -> None:
    with TestClient(app) as klijent:
        prijava = klijent.post(
            "/prijava", data={"kod": "KOM", "pin": "1234"}, follow_redirects=False
        )
        assert prijava.status_code == 303
        odgovor = klijent.get("/audit")
        assert odgovor.status_code == 403


def test_audit_prikazuje_zapise(admin: TestClient) -> None:
    _dodaj(entitet="ugovor", opis="Kreiran ugovor A", datum="2026-01-02")
    _dodaj(entitet="dispozicija", opis="Izdana dispozicija B", datum="2026-01-03")

    odgovor = admin.get("/audit")
    assert odgovor.status_code == 200
    assert "Kreiran ugovor A" in odgovor.text
    assert "Izdana dispozicija B" in odgovor.text
    assert "2 prikazano / 2 ukupno" in odgovor.text


def test_audit_filter_entitet(admin: TestClient) -> None:
    _dodaj(entitet="ugovor", opis="Zapis ugovora")
    _dodaj(entitet="otprema", opis="Zapis otpreme")

    odgovor = admin.get("/audit?entitet=ugovor")
    assert odgovor.status_code == 200
    assert "Zapis ugovora" in odgovor.text
    assert "Zapis otpreme" not in odgovor.text


def test_audit_filter_korisnik(admin: TestClient) -> None:
    kom_id = _id_korisnika("KOM")
    admin_id = _id_korisnika("ADM")
    _dodaj(opis="KOM zapis", korisnik_id=kom_id)
    _dodaj(opis="ADM zapis", korisnik_id=admin_id)

    odgovor = admin.get(f"/audit?korisnik_id={kom_id}")
    assert odgovor.status_code == 200
    assert "KOM zapis" in odgovor.text
    assert "ADM zapis" not in odgovor.text


def test_audit_pretraga(admin: TestClient) -> None:
    _dodaj(opis="Poseban opis za pretragu")
    _dodaj(opis="Drugi zapis")

    odgovor = admin.get("/audit?q=poseban")
    assert odgovor.status_code == 200
    assert "Poseban opis za pretragu" in odgovor.text
    assert "Drugi zapis" not in odgovor.text


def test_audit_paginacija(admin: TestClient) -> None:
    with db.connect() as conn:
        with db.transaction(conn):
            for broj in range(150):
                conn.execute(
                    "INSERT INTO audit (entitet, entitet_id, radnja, opis, datum) "
                    "VALUES ('ugovor', ?, 'izmjena', ?, '2026-01-01')",
                    (broj, f"zapis-{broj}"),
                )

    prva = admin.get("/audit")
    assert prva.status_code == 200
    assert "100 prikazano / 150 ukupno" in prva.text
    assert "stranica 1 / 2" in prva.text

    druga = admin.get("/audit?stranica=2")
    assert druga.status_code == 200
    assert "50 prikazano / 150 ukupno" in druga.text
    assert "stranica 2 / 2" in druga.text


def test_audit_sortira_najnovije_prvo(admin: TestClient) -> None:
    _dodaj(opis="STARIJI", datum="2026-01-01")
    _dodaj(opis="NOVIJI", datum="2026-02-01")

    odgovor = admin.get("/audit")
    assert odgovor.text.index("NOVIJI") < odgovor.text.index("STARIJI")


def test_audit_neispravan_filter_ne_puca(admin: TestClient) -> None:
    _dodaj(opis="Zapis")
    odgovor = admin.get("/audit?korisnik_id=abc&stranica=xyz")
    assert odgovor.status_code == 200
    assert "Zapis" in odgovor.text
