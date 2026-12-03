from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def env_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    putanja = tmp_path / "dispozicije.db"
    monkeypatch.setenv("DISPOZICIJE_DB", str(putanja))
    return putanja


def test_nadzorna_ploca_zahtijeva_prijavu(env_db: Path) -> None:
    with TestClient(app) as klijent:
        odgovor = klijent.get("/dashboard", follow_redirects=False)
    assert odgovor.status_code == 303
    assert odgovor.headers["location"] == "/prijava"


def test_nadzorna_ploca_prikazuje_kpi(env_db: Path) -> None:
    with TestClient(app) as klijent:
        klijent.post("/prijava", data={"kod": "ADM", "pin": "1234"})
        odgovor = klijent.get("/dashboard")
        radni = klijent.get("/radni")
    assert odgovor.status_code == 200
    for natpis in (
        "Otvorene dispozicije",
        "Zatvorene dispozicije",
        "Otpremljeno",
        "Ugovori",
        "JN bez uplate",
        "Kupci",
    ):
        assert natpis in odgovor.text
    assert 'href="/dashboard"' in radni.text


def test_sumarija_vidi_samo_svoje_podatke(env_db: Path) -> None:
    with TestClient(app) as klijent:
        klijent.post("/prijava", data={"kod": "JA", "pin": "1234"})
        odgovor = klijent.get("/dashboard")
    assert odgovor.status_code == 200
    assert "Drežnica" in odgovor.text
    assert "Jasenak" not in odgovor.text
