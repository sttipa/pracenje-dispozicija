from __future__ import annotations

import csv
from io import StringIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture
def env_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    putanja = tmp_path / "dispozicije.db"
    monkeypatch.setenv("DISPOZICIJE_DB", str(putanja))
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setenv("DISPOZICIJE_UPLOADS", str(uploads))
    return putanja


@pytest.fixture
def client(env_db: Path):
    with TestClient(app) as klijent:
        prijava = klijent.post(
            "/prijava", data={"kod": "ADM", "pin": "1234"}, follow_redirects=False
        )
        assert prijava.status_code == 303, prijava.text
        yield klijent


def _id(seed_key: str) -> int:
    red = db.fetch_one("SELECT id FROM vrsta WHERE seed_key = ?", (seed_key,))
    assert red is not None
    return int(red["id"])


def _id_klasa(seed_key: str) -> int:
    red = db.fetch_one("SELECT id FROM klasa WHERE seed_key = ?", (seed_key,))
    assert red is not None
    return int(red["id"])


def _novi_kupac(naziv: str, oib: str) -> int:
    with db.connect() as conn:
        with db.transaction(conn):
            cur = conn.execute(
                "INSERT INTO kupac (naziv, oib, blokiran) VALUES (?, ?, 0)",
                (naziv, oib),
            )
            return int(cur.lastrowid)


def _novi_ugovor(kupac_id: int, napomena: str | None = None) -> None:
    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO ugovor "
                "(godina, kupac_id, vrsta_id, klasa_id, tip, kolicina_ugovorena, napomena) "
                "VALUES (?, ?, ?, ?, 'TR', 100, ?)",
                (2026, kupac_id, _id("vrsta:BUKVA"), _id_klasa("klasa:I-III"), napomena),
            )


def _redovi(odgovor) -> list[list[str]]:
    tekst = odgovor.content.decode("utf-8")
    assert tekst.startswith("\ufeff")
    return list(csv.reader(StringIO(tekst.lstrip("\ufeff")), delimiter=";"))


def test_izvoz_zahtijeva_prijavu(env_db: Path) -> None:
    with TestClient(app) as gost:
        odgovor = gost.get("/radni/izvoz?sekcija=ugovori", follow_redirects=False)
    assert odgovor.status_code == 303
    assert odgovor.headers["location"].startswith("/prijava")


def test_izvoz_nepoznate_sekcije(client: TestClient) -> None:
    odgovor = client.get("/radni/izvoz?sekcija=nepostoji")
    assert odgovor.status_code == 400


def test_izvoz_prazne_sekcije(client: TestClient) -> None:
    odgovor = client.get("/radni/izvoz?sekcija=otpreme")
    assert odgovor.status_code == 200
    assert odgovor.headers["content-type"].startswith("text/csv")
    assert "attachment" in odgovor.headers["content-disposition"]
    redovi = _redovi(odgovor)
    assert redovi == [["Nema podataka za odabrane filtre."]]


def test_izvoz_ugovora_sadrzi_zaglavlje_i_podatke(client: TestClient) -> None:
    kupac_id = _novi_kupac("Kupac Izvoz", "999")
    _novi_ugovor(kupac_id, napomena="test izvoz")
    odgovor = client.get("/radni/izvoz?sekcija=ugovori")
    assert odgovor.status_code == 200
    redovi = _redovi(odgovor)
    zaglavlje, podaci = redovi[0], redovi[1]
    assert "kupac" in zaglavlje
    assert "kolicina_ugovorena" in zaglavlje
    assert len(redovi) == 2
    assert podaci[zaglavlje.index("kupac")] == "Kupac Izvoz"


def test_izvoz_ogranicava_formule(client: TestClient) -> None:
    kupac_id = _novi_kupac("Kupac Formula", "1000")
    _novi_ugovor(kupac_id, napomena="=2+2")
    odgovor = client.get("/radni/izvoz?sekcija=ugovori")
    redovi = _redovi(odgovor)
    zaglavlje = redovi[0]
    assert redovi[1][zaglavlje.index("napomena")] == "'=2+2"


def test_izvoz_obuhvaca_sve_stranice(client: TestClient) -> None:
    for i in range(25):
        kupac_id = _novi_kupac(f"Kupac {i:02d}", str(2000 + i))
        _novi_ugovor(kupac_id)
    odgovor = client.get("/radni/izvoz?sekcija=ugovori")
    redovi = _redovi(odgovor)
    assert len(redovi) == 26

def test_izvoz_ne_sadrzi_tehnicke_id_stupce(client: TestClient) -> None:
    kupac_id = _novi_kupac("Kupac Bez ID", "3001")
    _novi_ugovor(kupac_id)
    odgovor = client.get("/radni/izvoz?sekcija=ugovori")
    zaglavlje = _redovi(odgovor)[0]
    assert "id" not in zaglavlje
    assert not any(stupac.endswith("_id") for stupac in zaglavlje)


def test_izvoz_primjenjuje_filter_i_sort(client: TestClient) -> None:
    for naziv, oib in (("Filter A", "3002"), ("Filter B", "3003"), ("Ostali", "3004")):
        _novi_ugovor(_novi_kupac(naziv, oib))
    odgovor = client.get(
        "/radni/izvoz",
        params={
            "sekcija": "ugovori",
            "ug_pretraga": "Filter",
            "ug_sort": "kupac",
            "ug_smjer": "desc",
        },
    )
    redovi = _redovi(odgovor)
    zaglavlje = redovi[0]
    assert len(redovi) == 3
    assert redovi[1][zaglavlje.index("kupac")] == "Filter B"
    assert redovi[2][zaglavlje.index("kupac")] == "Filter A"


def test_izvoz_dokumenata_prikazuje_broj_datoteka(client: TestClient) -> None:
    kupac_id = _novi_kupac("Kupac Dokumenti", "3005")
    _novi_ugovor(kupac_id)
    odgovor = client.get("/radni/izvoz?sekcija=dokumenti")
    redovi = _redovi(odgovor)
    zaglavlje = redovi[0]
    assert "broj_dokumenata" in zaglavlje
    assert redovi[1][zaglavlje.index("broj_dokumenata")] == "0"
    assert "id" not in zaglavlje


def test_csv_link_se_mijenja_po_tabu(client: TestClient) -> None:
    html = client.get("/radni?sekcija=jn").text
    assert '"ugovori": "/radni/izvoz?sekcija=ugovori' in html
    assert '"jn":' not in html
    assert 'id="izvoz-red"' in html
