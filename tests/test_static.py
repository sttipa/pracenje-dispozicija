from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def env_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    putanja = tmp_path / "dispozicije.db"
    monkeypatch.setenv("DISPOZICIJE_DB", str(putanja))
    return putanja


def test_zajednicki_css_se_posluzuje(env_db: Path) -> None:
    with TestClient(app) as klijent:
        odgovor = klijent.get("/static/app.css")
    assert odgovor.status_code == 200
    assert ".radni .panel" in odgovor.text
    assert ".registri .obrasci" in odgovor.text
    assert ".audit .filter" in odgovor.text
    assert ".dashboard .kpi" in odgovor.text
    assert "@media (max-width: 760px)" in odgovor.text
    assert ":focus-visible" in odgovor.text


def test_pozadina_prijave_je_optimizirana(env_db: Path) -> None:
    putanja = Path(__file__).resolve().parents[1] / "app" / "static" / "prijava-akcent.webp"
    assert putanja.is_file()
    assert putanja.stat().st_size < 300_000
    with TestClient(app) as klijent:
        odgovor = klijent.get("/static/prijava-akcent.webp")
    assert odgovor.status_code == 200
    assert odgovor.headers["content-type"] == "image/webp"


def test_get_filter_forme_ne_sadrze_csrf(env_db: Path) -> None:
    with TestClient(app) as klijent:
        klijent.post("/prijava", data={"kod": "ADM", "pin": "1234"})
        stranice = [klijent.get("/radni"), klijent.get("/audit")]
    obrazac = re.compile(r'<form[^>]*method="get"[^>]*>(.*?)</form>', re.S)
    for odgovor in stranice:
        assert odgovor.status_code == 200
        for sadrzaj in obrazac.findall(odgovor.text):
            assert "name=\"csrf\"" not in sadrzaj


def test_stranice_koriste_zajednicki_css(env_db: Path) -> None:
    with TestClient(app) as klijent:
        prijava = klijent.post(
            "/prijava", data={"kod": "ADM", "pin": "1234"}, follow_redirects=False
        )
        assert prijava.status_code == 303
        radni = klijent.get("/radni")
        audit = klijent.get("/audit")
        registri = klijent.get("/registri")
    for odgovor in (radni, audit, registri):
        assert odgovor.status_code == 200
        assert 'href="/static/app.css"' in odgovor.text
