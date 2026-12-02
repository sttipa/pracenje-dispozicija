from __future__ import annotations

import time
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
def klijent(env_db: Path):
    with TestClient(app) as test_klijent:
        yield test_klijent


def _adm_id() -> int:
    red = db.fetch_one("SELECT id FROM korisnik WHERE kod = 'ADM'")
    assert red is not None
    return int(red["id"])


def _pogresan(klijent: TestClient, kod: str = "ADM"):
    return klijent.post(
        "/prijava", data={"kod": kod, "pin": "0000"}, follow_redirects=False
    )


def _ispravan(klijent: TestClient, kod: str = "ADM"):
    return klijent.post(
        "/prijava", data={"kod": kod, "pin": "1234"}, follow_redirects=False
    )


def test_lockout_nakon_max_pokusaja(klijent: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPOZICIJE_MAX_POKUSAJA", "3")
    monkeypatch.setenv("DISPOZICIJE_LOCKOUT_MIN", "1")

    assert _pogresan(klijent).status_code == 400
    assert _pogresan(klijent).status_code == 400
    treci = _pogresan(klijent)
    assert treci.status_code == 429
    assert "zaključan" in treci.text.lower()

    zakljucan = _ispravan(klijent)
    assert zakljucan.status_code == 429
    assert "Pokušajte ponovno" in zakljucan.text


def test_uspjesna_prijava_resetira_brojac(
    klijent: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISPOZICIJE_MAX_POKUSAJA", "3")

    assert _pogresan(klijent).status_code == 400
    assert _pogresan(klijent).status_code == 400
    assert _ispravan(klijent).status_code == 303

    assert _pogresan(klijent).status_code == 400
    assert _pogresan(klijent).status_code == 400


def test_lockout_istice(klijent: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPOZICIJE_MAX_POKUSAJA", "1")
    monkeypatch.setenv("DISPOZICIJE_LOCKOUT_MIN", "15")

    assert _pogresan(klijent).status_code == 429
    assert _ispravan(klijent).status_code == 429

    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute(
                "UPDATE prijava_pokusaj SET zakljucan_do = ? WHERE korisnik_id = ?",
                (int(time.time()) - 1, _adm_id()),
            )

    assert _ispravan(klijent).status_code == 303


def test_neuspjesi_i_lockout_se_auditiraju(
    klijent: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISPOZICIJE_MAX_POKUSAJA", "2")

    assert _pogresan(klijent).status_code == 400
    assert _pogresan(klijent).status_code == 429

    radnje = {
        red["radnja"]
        for red in db.fetch_all(
            "SELECT radnja FROM audit WHERE entitet = 'korisnik' AND entitet_id = ?",
            (_adm_id(),),
        )
    }
    assert "neuspjela prijava" in radnje
    assert "zaključan račun" in radnje


def test_nepoznat_kod_se_ne_biljezi(klijent: TestClient) -> None:
    odgovor = _pogresan(klijent, kod="NEPOSTOJI")
    assert odgovor.status_code == 400
    assert "Neispravna šifra ili PIN." in odgovor.text
    assert db.fetch_all("SELECT * FROM prijava_pokusaj") == []


def test_lockout_je_konfigurabilan(klijent: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPOZICIJE_MAX_POKUSAJA", "2")

    assert _pogresan(klijent).status_code == 400
    assert _pogresan(klijent).status_code == 429
