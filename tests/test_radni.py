from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import db, radni
from app.main import app
from app.seed import seed_database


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
    for tablica in ("sumarija", "vrsta", "klasa", "korisnik"):
        red = db.fetch_one(f"SELECT id FROM {tablica} WHERE seed_key = ?", (seed_key,))
        if red is not None:
            return int(red["id"])
    raise AssertionError(f"Nema seed_key {seed_key}")


def _prijavi(client: TestClient, kod: str) -> None:
    client.post("/odjava", follow_redirects=False)
    odgovor = client.post(
        "/prijava", data={"kod": kod, "pin": "1234"}, follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text


def _novi_kupac(naziv: str = "Kupac A", oib: str = "100") -> int:
    with db.connect() as conn:
        with db.transaction(conn):
            cur = conn.execute(
                "INSERT INTO kupac (naziv, oib, blokiran) VALUES (?, ?, 0)", (naziv, oib)
            )
            return int(cur.lastrowid)


def _ugovor_podaci(kupac_id: int, kolicina: float = 100) -> dict[str, str]:
    return {
        "godina": "2026",
        "kupac_id": str(kupac_id),
        "vrsta_id": str(_id("vrsta:BUKVA")),
        "klasa_id": str(_id("klasa:I-III")),
        "tip": "TR",
        "kolicina_ugovorena": str(kolicina),
        "napomena": "test ugovor",
    }


def _novi_ugovor(client: TestClient, kupac_id: int, kolicina: float = 100) -> int:
    odgovor = client.post(
        "/radni/ugovori/novo", data=_ugovor_podaci(kupac_id, kolicina), follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one(
        "SELECT id FROM ugovor WHERE kupac_id = ? AND kolicina_ugovorena = ?",
        (kupac_id, kolicina),
    )
    assert red is not None
    return int(red["id"])


def _dispozicija_podaci(
    kupac_id: int,
    broj: str = "D-1",
    kolicina: float = 10,
    ugovor_id: int | None = None,
    potvrda_ugovora: bool = False,
) -> dict[str, str]:
    if ugovor_id is None:
        red = db.fetch_one(
            "SELECT id FROM ugovor WHERE godina = 2026 AND kupac_id = ? AND vrsta_id = ? AND klasa_id = ? AND tip = 'TR' ORDER BY id DESC",
            (kupac_id, _id("vrsta:BUKVA"), _id("klasa:I-III")),
        )
        if red is not None:
            ugovor_id = int(red["id"])
    return {
        "broj": broj,
        "godina": "2026",
        "sumarija_id": str(_id("sumarija:JA")),
        "kupac_id": str(kupac_id),
        "ugovor_id": "" if ugovor_id is None else str(ugovor_id),
        "vrsta_id": str(_id("vrsta:BUKVA")),
        "klasa_id": str(_id("klasa:I-III")),
        "tip": "TR",
        "kolicina": str(kolicina),
        "datum_izdavanja": "2026-01-15",
        "status": "otvorena",
        "napomena": "",
        "potvrda_ugovora": "1" if potvrda_ugovora else "0",
    }


def _nova_dispozicija(
    client: TestClient,
    kupac_id: int,
    broj: str = "D-1",
    kolicina: float = 10,
    ugovor_id: int | None = None,
) -> int:
    if ugovor_id is None:
        postojeci = db.fetch_one(
            "SELECT id FROM ugovor WHERE godina = 2026 AND kupac_id = ? AND vrsta_id = ? AND klasa_id = ? AND tip = 'TR'",
            (kupac_id, _id("vrsta:BUKVA"), _id("klasa:I-III")),
        )
        ugovor_id = int(postojeci["id"]) if postojeci else _novi_ugovor(client, kupac_id, max(kolicina, 100))
    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(kupac_id, broj, kolicina, ugovor_id),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one("SELECT id FROM dispozicija WHERE broj = ?", (broj,))
    assert red is not None
    return int(red["id"])


def _jn_podaci(
    kupac_id: int,
    broj: str = "JN 26-01",
    datum_otvaranja: str | None = None,
    placeno: str = "DA",
    sumarija_kod: str = "JA",
) -> dict[str, str]:
    return {
        "broj": broj,
        "kupac_id": str(kupac_id),
        "sumarija_id": str(_id(f"sumarija:{sumarija_kod}")),
        "datum_otvaranja": datum_otvaranja or date.today().isoformat(),
        "placeno": placeno,
        "napomena": "",
    }


def _novi_jn(client: TestClient, kupac_id: int, broj: str, **kwargs: str) -> int:
    odgovor = client.post(
        "/radni/jn/novo",
        data=_jn_podaci(kupac_id, broj, **kwargs),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one("SELECT id FROM jn WHERE broj = ?", (broj,))
    assert red is not None
    return int(red["id"])


def _jn_dispozicija_podaci(
    jn_id: int,
    broj: str = "JD-1",
    kolicina: float = 10,
    sumarija_kod: str = "JA",
    napomena: str = "",
) -> dict[str, str]:
    jn = db.fetch_one("SELECT kupac_id FROM jn WHERE id = ?", (jn_id,))
    assert jn is not None
    return {
        "jn_id": str(jn_id),
        "broj": broj,
        "godina": "2026",
        "sumarija_id": str(_id(f"sumarija:{sumarija_kod}")),
        "kupac_id": str(jn["kupac_id"]),
        "vrsta_id": str(_id("vrsta:BUKVA")),
        "klasa_id": str(_id("klasa:I-III")),
        "tip": "TR",
        "kolicina": str(kolicina),
        "datum_izdavanja": date.today().isoformat(),
        "status": "otvorena",
        "napomena": napomena,
    }


def _nova_jn_dispozicija(
    client: TestClient, jn_id: int, broj: str, kolicina: float = 10, napomena: str = ""
) -> int:
    jn = db.fetch_one(
        """
        SELECT s.seed_key
        FROM jn j
        JOIN sumarija s ON s.id = j.sumarija_id
        WHERE j.id = ?
        """,
        (jn_id,),
    )
    assert jn is not None
    sumarija_kod = str(jn["seed_key"]).split(":", 1)[-1]
    _prijavi(client, "ADM")
    odgovor = client.post(
        "/radni/javno_nadmetanje/novo",
        data=_jn_dispozicija_podaci(jn_id, broj, kolicina, sumarija_kod, napomena),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    _prijavi(client, "ADM")
    red = db.fetch_one("SELECT id FROM dispozicija WHERE broj = ?", (broj,))
    assert red is not None
    return int(red["id"])


def _otprema_podaci(
    broj: str, dispozicija_id: int, kolicina: float = 1, ponistena: bool = False
) -> dict[str, str]:
    podaci = {
        "broj_popratnice": broj,
        "dispozicija_id": str(dispozicija_id),
        "datum": "2026-01-16",
        "kolicina": str(kolicina),
        "napomena": "",
        "ponistena": "1" if ponistena else "0",
    }
    if ponistena:
        podaci["ponistena_razlog"] = "Greška u broju"
    return podaci


def test_radna_stranica_i_navigacija(client: TestClient) -> None:
    odgovor = client.get("/radni")
    assert odgovor.status_code == 200
    for kljuc in ("ugovori", "dispozicije", "otpreme", "blokade"):
        assert f'id="rad-{kljuc}"' in odgovor.text
        assert f'id="obrazak-{kljuc}-novi"' in odgovor.text
    assert 'data-tab="rad-jn"' in odgovor.text
    assert 'data-tab="rad-javno_nadmetanje"' in odgovor.text
    assert 'data-tab="rad-jn_popratnice"' in odgovor.text
    assert 'href="/radni">Radni modul' in client.get("/registri").text


def test_ugovor_i_dispozicija_potvrda_raspolozivosti_i_audit(client: TestClient) -> None:
    kupac_id = _novi_kupac()
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    assert db.fetch_one("SELECT entitet, radnja FROM audit WHERE entitet = 'ugovor'") == {
        "entitet": "ugovor",
        "radnja": "kreiranje",
    }

    _nova_dispozicija(client, kupac_id, "D-1", 40, ugovor_id)
    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(kupac_id, "D-2", 70, ugovor_id),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Na ugovoru je raspolo" in odgovor.text and "60.00 m3" in odgovor.text
    assert db.count_rows("dispozicija") == 1
    assert db.count_rows("audit") == 2


def test_blokada_kupca_sprjecava_dispoziciju(client: TestClient) -> None:
    kupac_id = _novi_kupac("Blokirani", "101")
    ugovor_id = _novi_ugovor(client, kupac_id)

    odgovor = client.post(
        "/radni/blokade/novo",
        data={
            "kupac_id": str(kupac_id),
            "korisnik_id": str(_id("korisnik:komercijala")),
            "datum": "2026-02-01",
            "blokada_razlog": "Ne podmiruje račune",
            "blokada_od": "2026-02-01",
            "blokada_do": "2026-03-01",
            "napomena": "STOP potvrda",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    assert db.fetch_one("SELECT blokiran FROM kupac WHERE id = ?", (kupac_id,))["blokiran"] == 1
    assert db.count_rows("stop_potvrda") == 1
    assert db.fetch_one("SELECT radnja FROM audit WHERE entitet = 'stop_potvrda'")["radnja"] == "kreiranje"

    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(kupac_id, "D-BLOK", 5, ugovor_id),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "blokiran" in odgovor.text
    assert db.count_rows("dispozicija") == 0

    odgovor = client.post(
        f"/radni/blokade/{kupac_id}/odblokiraj", follow_redirects=False
    )
    assert odgovor.status_code == 303
    assert db.fetch_one("SELECT blokiran FROM kupac WHERE id = ?", (kupac_id,))["blokiran"] == 0
    assert db.fetch_one(
        "SELECT radnja FROM audit WHERE entitet = 'kupac' AND radnja = 'odblokiranje'"
    ) is not None


def test_sumarija_zatvara_dispoziciju_i_vraca_ostatak_ugovoru(
    client: TestClient,
) -> None:
    kupac_id = _novi_kupac("Kupac povrat", "110")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    dispozicija_id = _nova_dispozicija(client, kupac_id, "D-POVRAT", 100, ugovor_id)

    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-POVRAT", dispozicija_id, 98.15),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text

    _prijavi(client, "JA")
    odgovor = client.get("/radni?sekcija=dispozicije")
    assert "Zatvori dispoziciju" in odgovor.text

    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/zatvori", follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text

    red = db.fetch_one(
        """
        SELECT kolicina, kolicina_eff, povratak_ugovoru, status, closed_at,
               zatvorena_po, zatvorena_napomena
        FROM dispozicija WHERE id = ?
        """,
        (dispozicija_id,),
    )
    assert red["kolicina_eff"] == pytest.approx(98.15)
    assert red["povratak_ugovoru"] == pytest.approx(1.85)
    assert red["status"] == "zatvorena"
    assert red["closed_at"] is not None
    assert red["zatvorena_po"] == _id("korisnik:sumarija:JA")
    assert "vraćeno ugovoru" in red["zatvorena_napomena"]

    preostalo = db.fetch_one(
        """
        SELECT u.kolicina_ugovorena - COALESCE((
            SELECT SUM(COALESCE(d.kolicina_eff, d.kolicina))
            FROM dispozicija d WHERE d.ugovor_id = u.id
        ), 0) AS preostalo
        FROM ugovor u WHERE u.id = ?
        """,
        (ugovor_id,),
    )
    assert preostalo["preostalo"] == pytest.approx(1.85)

    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/obrisi", follow_redirects=False
    )
    assert odgovor.status_code == 400
    assert "trajno zatvorena" in odgovor.text

    otprema = db.fetch_one(
        "SELECT id FROM otprema WHERE broj_popratnice = 'P-POVRAT'"
    )
    odgovor = client.post(
        f"/radni/otpreme/{otprema['id']}/izmijeni",
        data=_otprema_podaci("P-POVRAT", dispozicija_id, 98.15, True),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "trajno zatvorena" in odgovor.text

    _prijavi(client, "ADM")
    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(kupac_id, "D-PREKO", 2, ugovor_id),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "raspoloživo još 1.85" in odgovor.text
    assert db.fetch_one("SELECT id FROM dispozicija WHERE broj = 'D-PREKO'") is None

    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/vrati",
        data={"razlog": "Potrebna dodatna otprema"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one(
        """
        SELECT kolicina_eff, povratak_ugovoru, status, closed_at, zatvorena_po
        FROM dispozicija WHERE id = ?
        """,
        (dispozicija_id,),
    )
    assert red == {
        "kolicina_eff": None,
        "povratak_ugovoru": None,
        "status": "otvorena",
        "closed_at": None,
        "zatvorena_po": None,
    }
    audit = db.fetch_one(
        """
        SELECT opis FROM audit
        WHERE entitet = 'dispozicija' AND entitet_id = ?
          AND radnja = 'vracanje_u_otvorenu'
        """,
        (dispozicija_id,),
    )
    assert audit is not None
    assert "Potrebna dodatna otprema" in audit["opis"]


def test_admin_moze_ponovno_otvoriti_automatski_zatvorenu_dispoziciju(
    client: TestClient,
) -> None:
    kupac_id = _novi_kupac("Kupac auto reopen", "113")
    ugovor_id = _novi_ugovor(client, kupac_id, 10)
    dispozicija_id = _nova_dispozicija(client, kupac_id, "D-AUTO", 10, ugovor_id)
    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-AUTO", dispozicija_id, 10),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    assert db.fetch_one(
        "SELECT status FROM dispozicija WHERE id = ?", (dispozicija_id,)
    )["status"] == "zatvorena"

    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/vrati", follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one(
        "SELECT status, kolicina_eff, closed_at FROM dispozicija WHERE id = ?",
        (dispozicija_id,),
    )
    assert red == {"status": "otvorena", "kolicina_eff": None, "closed_at": None}


def test_samo_maticna_sumarija_moze_zatvoriti_dispoziciju(client: TestClient) -> None:
    kupac_id = _novi_kupac("Kupac tuđa šumarija", "111")
    ugovor_id = _novi_ugovor(client, kupac_id, 10)
    podaci = _dispozicija_podaci(kupac_id, "D-JB", 10, ugovor_id)
    podaci["sumarija_id"] = str(_id("sumarija:JB"))
    odgovor = client.post(
        "/radni/dispozicije/novo", data=podaci, follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text
    dispozicija_id = int(
        db.fetch_one("SELECT id FROM dispozicija WHERE broj = 'D-JB'")["id"]
    )

    _prijavi(client, "JA")
    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/zatvori", follow_redirects=False
    )
    assert odgovor.status_code == 403
    red = db.fetch_one(
        "SELECT kolicina_eff, status FROM dispozicija WHERE id = ?",
        (dispozicija_id,),
    )
    assert red == {"kolicina_eff": None, "status": "otvorena"}

    _prijavi(client, "KOM")
    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/zatvori", follow_redirects=False
    )
    assert odgovor.status_code == 403


def test_ruzno_zatvaranje_dispozicije_nije_dopusteno(client: TestClient) -> None:
    kupac_id = _novi_kupac("Kupac ručno", "112")
    ugovor_id = _novi_ugovor(client, kupac_id, 10)
    dispozicija_id = _nova_dispozicija(client, kupac_id, "D-RUCNO", 10, ugovor_id)

    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/izmijeni",
        data=_dispozicija_podaci(kupac_id, "D-RUCNO", 10, ugovor_id),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    podaci = _dispozicija_podaci(kupac_id, "D-RUCNO", 10, ugovor_id)
    podaci["status"] = "zatvorena"
    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/izmijeni",
        data=podaci,
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Zatvori dispoziciju" in odgovor.text
    red = db.fetch_one(
        "SELECT status, kolicina_eff FROM dispozicija WHERE id = ?",
        (dispozicija_id,),
    )
    assert red == {"status": "otvorena", "kolicina_eff": None}


def test_hrvatski_znakovi_u_radnom_sucelju(client: TestClient) -> None:
    odgovor = client.get("/radni?sekcija=dispozicije")
    assert odgovor.status_code == 200
    assert "Količina" in odgovor.text
    assert "Šumarija" in odgovor.text
    assert "Očisti" in odgovor.text
    assert "Koli?" not in odgovor.text


def test_radna_stranica_ima_scroll_na_vrh(client: TestClient) -> None:
    html = client.get("/radni").text
    assert "history.scrollRestoration = 'manual'" in html
    assert "function vratiNaVrh()" in html


def test_otprema_zatvara_dispoziciju_a_ponistenje_je_otvara(client: TestClient) -> None:
    kupac_id = _novi_kupac()
    ugovor_id = _novi_ugovor(client, kupac_id, 10)
    dispozicija_id = _nova_dispozicija(client, kupac_id, "D-FULL", 10, ugovor_id)

    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-1", dispozicija_id, 10),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    dispozicija = db.fetch_one(
        "SELECT status, closed_at FROM dispozicija WHERE id = ?", (dispozicija_id,)
    )
    assert dispozicija["status"] == "zatvorena"
    assert dispozicija["closed_at"] is not None

    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-2", dispozicija_id, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "zatvorena" in odgovor.text

    otprema = db.fetch_one("SELECT id FROM otprema WHERE broj_popratnice = 'P-1'")
    odgovor = client.post(
        f"/radni/otpreme/{otprema['id']}/izmijeni",
        data=_otprema_podaci("P-1", dispozicija_id, 10, True),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    dispozicija = db.fetch_one(
        "SELECT status, closed_at FROM dispozicija WHERE id = ?", (dispozicija_id,)
    )
    assert dispozicija["status"] == "otvorena"
    assert dispozicija["closed_at"] is None


def test_duplicirana_popratnica_odbijena(client: TestClient) -> None:
    kupac_id = _novi_kupac()
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    dispozicija_id = _nova_dispozicija(client, kupac_id, "D-POP", 10, ugovor_id)

    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-ISTI", dispozicija_id, 1),
        follow_redirects=False,
    ).status_code == 303

    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci(" p-isti ", dispozicija_id, 2),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "već postoji" in odgovor.text
    assert db.count_rows("otprema") == 1


def test_neispravan_datum_i_kolicina_odbijeni(client: TestClient) -> None:
    kupac_id = _novi_kupac()
    podaci = _ugovor_podaci(kupac_id)
    odgovor = client.post(
        "/radni/ugovori/novo", data={**podaci, "godina": "abc"}, follow_redirects=False
    )
    assert odgovor.status_code == 400
    assert "broj" in odgovor.text

    odgovor = client.post(
        "/radni/ugovori/novo",
        data={**podaci, "kolicina_ugovorena": "0"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "pozitivan broj" in odgovor.text

    ugovor_id = _novi_ugovor(client, kupac_id)
    odgovor = client.post(
        "/radni/dispozicije/novo",
        data={**_dispozicija_podaci(kupac_id, "D-DATUM", 1, ugovor_id), "datum_izdavanja": "15.01.2026."},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "GGGG-MM-DD" in odgovor.text
    assert db.count_rows("ugovor") == 1
    assert db.count_rows("dispozicija") == 0


def test_brisanje_ugovora_sa_dispozicijom_je_odbijeno(client: TestClient) -> None:
    kupac_id = _novi_kupac()
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    _nova_dispozicija(client, kupac_id, "D-FK", 1, ugovor_id)

    odgovor = client.post(
        f"/radni/ugovori/{ugovor_id}/obrisi", follow_redirects=False
    )
    assert odgovor.status_code == 400
    assert "povezana vrijednost" in odgovor.text
    assert db.fetch_one("SELECT id FROM ugovor WHERE id = ?", (ugovor_id,)) is not None


def test_kljucna_polja_ugovora_se_ne_miju_izdanih_dispozicija(client: TestClient) -> None:
    kupac_id = _novi_kupac("Prvi", "110")
    drugi_kupac_id = _novi_kupac("Drugi", "111")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    _nova_dispozicija(client, kupac_id, "D-KLJUC", 10, ugovor_id)

    odgovor = client.post(
        f"/radni/ugovori/{ugovor_id}/izmijeni",
        data={**_ugovor_podaci(drugi_kupac_id), "kupac_id": str(drugi_kupac_id)},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Ključna polja ugovora" in odgovor.text
    assert db.fetch_one("SELECT kupac_id FROM ugovor WHERE id = ?", (ugovor_id,))["kupac_id"] == kupac_id


def test_kolicina_dispozicije_se_ne_moze_smanjiti_ispod_otpremljenog(client: TestClient) -> None:
    kupac_id = _novi_kupac()
    ugovor_id = _novi_ugovor(client, kupac_id, 10)
    dispozicija_id = _nova_dispozicija(client, kupac_id, "D-SMANJI", 10, ugovor_id)
    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-SMANJI", dispozicija_id, 10),
        follow_redirects=False,
    ).status_code == 303

    odgovor = client.post(
        f"/radni/dispozicije/{dispozicija_id}/izmijeni",
        data=_dispozicija_podaci(kupac_id, "D-SMANJI", 5),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "otpremljene količine" in odgovor.text
    assert db.fetch_one("SELECT kolicina FROM dispozicija WHERE id = ?", (dispozicija_id,))["kolicina"] == 10


def test_ugovori_u_dispoziciji_nose_kupca_za_filter(client: TestClient) -> None:
    prvi_kupac = _novi_kupac("Filter Kupac A", "300")
    drugi_kupac = _novi_kupac("Filter Kupac B", "301")
    prvi_ugovor = _novi_ugovor(client, prvi_kupac, 100)
    drugi_ugovor = _novi_ugovor(client, drugi_kupac, 100)

    html = client.get("/radni").text

    assert f'value="{prvi_ugovor}" data-kupac-id="{prvi_kupac}"' in html
    assert f'value="{drugi_ugovor}" data-kupac-id="{drugi_kupac}"' in html
    assert 'name="potvrda_ugovora" value="0" class="potvrda-ugovora"' in html
    assert "filtrirajUgovore" in html
    assert "data-godina" in html
    assert "data-vrsta-id" in html
    assert "data-klasa-id" in html


def test_dispozicija_ne_prihvaca_tudi_ugovor(client: TestClient) -> None:
    kupac_ugovora = _novi_kupac("Pravi kupac", "302")
    drugi_kupac = _novi_kupac("Krivi kupac", "303")
    ugovor_id = _novi_ugovor(client, kupac_ugovora, 100)

    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(drugi_kupac, "D-TUDI", 10, ugovor_id),
        follow_redirects=False,
    )

    assert odgovor.status_code == 400
    assert "drugom kupcu" in odgovor.text
    assert db.count_rows("dispozicija") == 0


def test_potvrda_ne_moze_otvoriti_dispoziciju_s_tudim_ugovorom(client: TestClient) -> None:
    kupac_ugovora = _novi_kupac("Pravi kupac potvrda", "312")
    drugi_kupac = _novi_kupac("Krivi kupac potvrda", "313")
    ugovor_id = _novi_ugovor(client, kupac_ugovora, 100)

    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(
            drugi_kupac, "D-TUDI-POTVRDA", 10, ugovor_id, potvrda_ugovora=True
        ),
        follow_redirects=False,
    )

    assert odgovor.status_code == 400
    assert "drugom kupcu" in odgovor.text
    assert db.fetch_one("SELECT id FROM dispozicija WHERE broj = ?", ("D-TUDI-POTVRDA",)) is None
    assert db.count_rows(
        "audit", "radnja = ?", ("potvrda_neuskladenog_ugovora",)
    ) == 0


def test_dispozicija_uz_potvrdu_prihvaca_drugu_godinu_vrstu_i_klasu(client: TestClient) -> None:
    kupac = _novi_kupac("Isti kupac potvrda", "314")
    ugovor_id = _novi_ugovor(client, kupac, 100)
    podaci = _dispozicija_podaci(
        kupac, "D-NEUSKLAD-POTVRDA", 10, ugovor_id, potvrda_ugovora=True
    )
    podaci["godina"] = "2027"
    podaci["vrsta_id"] = str(_id("vrsta:JELA"))
    podaci["klasa_id"] = str(_id("klasa:F-III"))

    odgovor = client.post(
        "/radni/dispozicije/novo", data=podaci, follow_redirects=False
    )

    assert odgovor.status_code == 303, odgovor.text
    zapis = db.fetch_one(
        """
        SELECT * FROM audit
        WHERE entitet = 'dispozicija' AND radnja = 'potvrda_neuskladenog_ugovora'
        """
    )
    assert zapis is not None
    assert zapis["korisnik_id"] == _id("korisnik:admin")
    assert f"Ugovor #{ugovor_id}" in zapis["opis"]
    for natpis in ("godina", "vrsta", "klasa"):
        assert natpis in zapis["opis"]
    assert "kupac (" not in zapis["opis"]


def test_blokada_bez_datuma_do_je_dopustena(client: TestClient) -> None:
    kupac_id = _novi_kupac("Dok ne plati", "304")
    podaci = {
        "kupac_id": str(kupac_id),
        "korisnik_id": str(_id("korisnik:komercijala")),
        "datum": "2026-02-01",
        "blokada_razlog": "Dok kupac ne plati račun",
        "blokada_od": "2026-02-01",
    }

    odgovor = client.post("/radni/blokade/novo", data=podaci, follow_redirects=False)

    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one("SELECT blokiran, blokada_do FROM kupac WHERE id = ?", (kupac_id,))
    assert red is not None
    assert red["blokiran"] == 1
    assert red["blokada_do"] is None


def test_prijava_je_obavezna(env_db: Path) -> None:
    with TestClient(app) as gost:
        odgovor = gost.get("/radni", follow_redirects=False)
        assert odgovor.status_code == 303
        assert odgovor.headers["location"] == "/prijava"
        assert gost.post("/radni/ugovori/novo", data={}, follow_redirects=False).status_code == 303


def test_prijava_sa_pogresnim_pinom_je_odbijena(env_db: Path) -> None:
    with TestClient(app) as klijent:
        odgovor = klijent.post("/prijava", data={"kod": "ADM", "pin": "0000"})
        assert odgovor.status_code == 400
        assert "Neispravna šifra ili PIN." in odgovor.text


def test_prijava_koristi_suptilne_pozadinske_slike(env_db: Path) -> None:
    with TestClient(app) as gost:
        odgovor = gost.get("/prijava")
        assert odgovor.status_code == 200, odgovor.text
        assert "/static/prijava-pozadina.avif" in odgovor.text
        assert "/static/prijava-akcent.webp" in odgovor.text
        assert 'class="prijava-kartica"' in odgovor.text
        assert 'action="/prijava"' in odgovor.text
        assert 'name="kod"' in odgovor.text
        assert 'name="pin"' in odgovor.text
        assert 'type="password"' in odgovor.text

        for putanja in ("/static/prijava-pozadina.avif", "/static/prijava-akcent.webp"):
            slika = gost.get(putanja)
            assert slika.status_code == 200, putanja
            assert slika.headers["content-type"].startswith("image/")


def test_sumarija_vidi_samo_svoje_dispozicije(client: TestClient) -> None:
    kupac_id = _novi_kupac("Tu�'a ��umarija", "305")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    podaci = _dispozicija_podaci(kupac_id, "D-JB", 5, ugovor_id)
    podaci["sumarija_id"] = str(_id("sumarija:JB"))
    assert client.post("/radni/dispozicije/novo", data=podaci, follow_redirects=False).status_code == 303

    client.post("/odjava", follow_redirects=False)
    prijava = client.post("/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False)
    assert prijava.status_code == 303

    html = client.get("/radni").text
    assert "Šumarija Drežnica" in html
    assert "Šumarija Jasenak" not in html
    assert "D-JB" not in html

    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(kupac_id, "D-JA", 5),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "samo komercijala" in odgovor.text


def test_sumarija_ne_moze_upisati_tudu_otpremu(client: TestClient) -> None:
    kupac_id = _novi_kupac("Ogulin", "306")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    podaci = _dispozicija_podaci(kupac_id, "D-OG", 5, ugovor_id)
    podaci["sumarija_id"] = str(_id("sumarija:JD"))
    assert client.post("/radni/dispozicije/novo", data=podaci, follow_redirects=False).status_code == 303
    dispozicija_id = int(db.fetch_one("SELECT id FROM dispozicija WHERE broj = 'D-OG'")["id"])

    client.post("/odjava", follow_redirects=False)
    assert client.post("/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False).status_code == 303

    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-TUDA", dispozicija_id, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "drugoj šumariji" in odgovor.text


def test_komercijala_ne_moze_pisati_popratnicu(client: TestClient) -> None:
    kupac_id = _novi_kupac("Komercijala", "307")
    dispozicija_id = _nova_dispozicija(client, kupac_id, "D-KOM", 10)

    client.post("/odjava", follow_redirects=False)
    assert client.post("/prijava", data={"kod": "KOM", "pin": "1234"}, follow_redirects=False).status_code == 303

    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-KOM", dispozicija_id, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "matična šumarija" in odgovor.text


@pytest.mark.parametrize("kod", ["KOM", "VOD", "ADM"])
def test_komercijala_voditelj_i_admin_mogu_izdati_dispoziciju(
    client: TestClient, kod: str
) -> None:
    kupac_id = _novi_kupac(f"Izdavalac {kod}", f"40{len(kod)}")
    _novi_ugovor(client, kupac_id, 100)

    client.post("/odjava", follow_redirects=False)
    prijava = client.post("/prijava", data={"kod": kod, "pin": "1234"}, follow_redirects=False)
    assert prijava.status_code == 303, prijava.text

    html = client.get("/radni").text
    assert 'id="obrazak-dispozicije-novi"' in html
    assert 'data-tab="rad-dispozicije"' in html
    assert "Nova dispozicija" in html

    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(kupac_id, f"D-{kod}", 5),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    assert db.fetch_one("SELECT id FROM dispozicija WHERE broj = ?", (f"D-{kod}",)) is not None


def test_tab_dispozicija_prikazuje_samo_jedan_obrazac_za_izmjenu(client: TestClient) -> None:
    kupac_id = _novi_kupac("Tabovi", "308")
    prvi = _nova_dispozicija(client, kupac_id, "D-TAB-1", 3)
    _nova_dispozicija(client, kupac_id, "D-TAB-2", 3)
    _nova_dispozicija(client, kupac_id, "D-TAB-3", 3)

    html = client.get(f"/radni?sekcija=dispozicije&uredi={prvi}").text

    pocetak = html.index('id="rad-dispozicije"')
    kraj = html.index('id="rad-javno_nadmetanje"')
    assert html[pocetak:kraj].count('class="obrazak"') == 2
    assert f'id="obrazak-dispozicije-{prvi}"' in html
    assert 'data-tab="rad-dispozicije"' in html
    assert 'Izmijeni' in html
    assert 'Izdaj i uređuj dispozicije' not in html


def test_sumarija_nema_matichne_tabove_ni_uvoz(client: TestClient) -> None:
    client.post("/odjava", follow_redirects=False)
    assert client.post("/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False).status_code == 303

    html = client.get("/radni").text

    assert 'data-tab="rad-dispozicije"' in html
    assert 'data-tab="rad-otpreme"' in html
    assert 'data-tab="rad-javno_nadmetanje"' in html
    assert 'data-tab="rad-jn_popratnice"' in html
    assert 'data-tab="rad-ugovori"' not in html
    assert 'data-tab="rad-blokade"' not in html
    assert 'data-tab="rad-jn"' not in html
    assert 'id="rad-jn_popratnice"' in html
    assert "JN_dispozicije" in html
    assert "JN_popratnice" in html
    assert 'id="obrazak-jn_popratnice-novi"' in html
    assert 'id="obrazak-javno_nadmetanje-novi"' not in html
    assert "Nova JN dispozicija" not in html
    assert "Uvoz kupaca i ugovora" not in html
    assert 'id="obrazak-dispozicije-novi"' not in html and "Nova dispozicija" not in html


def test_komercijala_vidi_matichne_tabove_bez_uredjivanja_popratnica(client: TestClient) -> None:
    client.post("/odjava", follow_redirects=False)
    assert client.post("/prijava", data={"kod": "KOM", "pin": "1234"}, follow_redirects=False).status_code == 303

    html = client.get("/radni").text

    assert 'data-tab="rad-ugovori"' in html
    assert 'data-tab="rad-dispozicije"' in html
    assert 'data-tab="rad-blokade"' in html
    assert 'data-tab="rad-otpreme"' in html
    assert 'data-tab="rad-jn"' in html
    assert 'data-tab="rad-javno_nadmetanje"' in html
    assert 'data-tab="rad-jn_popratnice"' in html
    assert 'id="rad-javno_nadmetanje"' in html
    assert 'id="rad-jn_popratnice"' in html
    assert 'id="obrazak-javno_nadmetanje-novi"' in html
    assert "Nova JN dispozicija" in html
    assert "Nova popratnica" not in html
    assert "Nova JN popratnica" not in html


def test_ugovori_filteri_i_izdano_preostalo(client: TestClient) -> None:
    kupac_a = _novi_kupac("Filter A", "401")
    kupac_b = _novi_kupac("Filter B", "402")
    ugovor_a = _novi_ugovor(client, kupac_a, 100)
    podaci_b = _ugovor_podaci(kupac_b, 50)
    podaci_b["godina"] = "2025"
    podaci_b["tip"] = "PR"
    odgovor = client.post("/radni/ugovori/novo", data=podaci_b, follow_redirects=False)
    assert odgovor.status_code == 303, odgovor.text
    _nova_dispozicija(client, kupac_a, "D-FILTER", 40, ugovor_a)

    html = client.get("/radni?sekcija=ugovori").text

    assert "Ugovoreno (m" in html
    assert "Napisano dispozicija" in html
    assert "Za napisati disp." in html
    assert "Za otpremiti" in html
    pocetak_reda = html.index("<td>Filter A</td>")
    red_a = html[pocetak_reda:html.index("</tr>", pocetak_reda)]
    assert "<td>100.00</td>" in red_a
    assert "<td>40.00</td>" in red_a  # napisano dispozicija
    assert ">60.00</td>" in red_a  # za napisati disp.
    assert ">100.00</td>" in red_a  # za otpremiti (nema otprema)

    def _panel_ugovora(odgovor) -> str:
        tekst = odgovor.text
        return tekst[tekst.index('id="rad-ugovori"'):tekst.index('id="rad-dispozicije"')]

    pretraga = _panel_ugovora(client.get("/radni?sekcija=ugovori&ug_pretraga=Filter%20B"))
    assert "<td>Filter B</td>" in pretraga
    assert "<td>Filter A</td>" not in pretraga
    assert "1 prikazano / 1 ukupno" in pretraga

    godina = _panel_ugovora(client.get("/radni?sekcija=ugovori&ug_godina=2025"))
    assert "<td>Filter B</td>" in godina
    assert "<td>Filter A</td>" not in godina

    tip = _panel_ugovora(client.get("/radni?sekcija=ugovori&ug_tip=PR"))
    assert "<td>Filter B</td>" in tip
    assert "<td>Filter A</td>" not in tip


def test_dispozicije_filter_pretraga_i_status(client: TestClient) -> None:
    kupac_id = _novi_kupac("Dis Filter", "403")
    _nova_dispozicija(client, kupac_id, "D-OTV-F", 5)
    _nova_dispozicija(client, kupac_id, "D-ZAT-F", 5)
    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute("UPDATE dispozicija SET status = 'zatvorena' WHERE broj = ?", ("D-ZAT-F",))

    pretraga = client.get("/radni?sekcija=dispozicije&dis_pretraga=D-OTV-F").text
    assert "<td>D-OTV-F</td>" in pretraga
    assert "<td>D-ZAT-F</td>" not in pretraga

    status = client.get("/radni?sekcija=dispozicije&dis_status=zatvorena").text
    assert "<td>D-ZAT-F</td>" in status
    assert "<td>D-OTV-F</td>" not in status


def test_otpreme_filter_pretraga_i_ponistena(client: TestClient) -> None:
    kupac_id = _novi_kupac("Otp Filter", "404")
    dispozicija_id = _nova_dispozicija(client, kupac_id, "D-OTP-F", 10)
    odgovor = client.post(
        "/radni/otpreme/novo", data=_otprema_podaci("P-OTP-F", dispozicija_id, 1), follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text
    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-PON-F", dispozicija_id, 2, ponistena=True),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text

    pretraga = client.get("/radni?sekcija=otpreme&otp_pretraga=P-OTP-F").text
    assert "P-OTP-F" in pretraga
    assert "P-PON-F" not in pretraga

    ponistena = client.get("/radni?sekcija=otpreme&otp_ponistena=1").text
    assert "P-PON-F" in ponistena
    assert "P-OTP-F" not in ponistena


def test_blokade_filter_pretraga(client: TestClient) -> None:
    kupac_id = _novi_kupac("Blok Filter", "405")
    odgovor = client.post(
        "/radni/blokade/novo",
        data={
            "kupac_id": str(kupac_id),
            "korisnik_id": str(_id("korisnik:komercijala")),
            "datum": "2026-02-01",
            "blokada_razlog": "Ne podmiruje račune",
            "blokada_od": "2026-02-01",
            "blokada_do": "2026-03-01",
            "napomena": "STOP potvrda",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text

    html = client.get("/radni?sekcija=blokade&blk_pretraga=405").text
    assert "Blok Filter" in html

    bez = client.get("/radni?sekcija=blokade&blk_pretraga=NEMA").text
    assert "Nema blokiranih kupaca." in bez


def test_ugovori_crveno_oznacavaju_blokiranog_kupca(client: TestClient) -> None:
    kupac_id = _novi_kupac("Crveni kupac", "406")
    _novi_ugovor(client, kupac_id, 10)

    odgovor = client.post(
        "/radni/blokade/novo",
        data={
            "kupac_id": str(kupac_id),
            "korisnik_id": str(_id("korisnik:komercijala")),
            "datum": "2026-02-01",
            "blokada_od": "2026-02-01",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    assert db.fetch_one("SELECT blokada_razlog FROM kupac WHERE id = ?", (kupac_id,))["blokada_razlog"] is None

    html = client.get("/radni?sekcija=ugovori").text
    pocetak = html.index('id="rad-ugovori"')
    kraj = html.index('id="rad-dispozicije"')
    panel = html[pocetak:kraj]

    assert 'class="blokiran-redak"' in panel
    assert "BLOKIRAN" in panel

    obrazac = client.get("/radni?sekcija=dispozicije&novo=1").text
    assert 'data-blokiran="1"' in obrazac
    assert "Kupac je blokiran — ne može dobiti novu dispoziciju." in obrazac


def test_dispozicija_bez_postojece_kombinacije_sprema_se_s_upozorenjem(client: TestClient) -> None:
    kupac_id = _novi_kupac("Bez vrste", "407")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    vrsta_id = _id("vrsta:BUKVA")
    klasa_id = _id("klasa:I-III")
    with db.connect() as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        with db.transaction(conn):
            conn.execute(
                "DELETE FROM vrsta_klasa WHERE vrsta_id = ? AND klasa_id = ? AND tip = 'TR'",
                (vrsta_id, klasa_id),
            )
        conn.execute("PRAGMA foreign_keys = ON")

    odgovor = client.post(
        "/radni/dispozicije/novo",
        data=_dispozicija_podaci(kupac_id, "D-BEZ-KOMBINACIJE", 5, ugovor_id),
        follow_redirects=True,
    )

    assert odgovor.status_code == 200
    assert "dispozicija je ipak spremljena" in odgovor.text
    assert db.fetch_one("SELECT id FROM dispozicija WHERE broj = ?", ("D-BEZ-KOMBINACIJE",)) is not None


def test_filteri_ne_reagiraju_na_velika_i_mala_slova(client: TestClient) -> None:
    kupac_id = _novi_kupac("Šerif d.o.o.", "408")
    _novi_ugovor(client, kupac_id, 20)

    za_mala = client.get(
        "/radni", params={"sekcija": "ugovori", "ug_pretraga": "šerif"}
    ).text
    za_velika = client.get(
        "/radni", params={"sekcija": "ugovori", "ug_pretraga": "ŠERIF"}
    ).text
    bez_dijakritika = client.get(
        "/radni", params={"sekcija": "ugovori", "ug_pretraga": "serif"}
    ).text

    for odgovor in (za_mala, za_velika, bez_dijakritika):
        assert "Šerif d.o.o." in odgovor
        assert "1 prikazano / 1 ukupno" in odgovor

    assert '.filter input[type="text"]' in za_mala
    assert "length < 3" in za_mala


def test_izjave_povecavaju_i_smanjuju_ugovor(client: TestClient) -> None:
    kupac_id = _novi_kupac("Izjave kupac", "409")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)

    for iznos in (50, -30):
        odgovor = client.post(
            f"/radni/ugovori/{ugovor_id}/izjave/novo",
            data={"iznos": str(iznos), "datum": "2026-02-01", "napomena": "Prijenos"},
            follow_redirects=False,
        )
        assert odgovor.status_code == 303, odgovor.text

    ukupno = db.fetch_one(
        "SELECT COALESCE(SUM(iznos), 0) AS iznos FROM izjava WHERE ugovor_id = ?",
        (ugovor_id,),
    )["iznos"]
    assert ukupno == 20

    html = client.get("/radni", params={"sekcija": "ugovori", "uredi": ugovor_id}).text
    assert "UGOVOR+IZJAVE" in html
    assert "Ukupno izjava: 20.00 m³" in html
    assert "+50.00" in html
    assert "-30.00" in html

    pocetak = html.index("<td>Izjave kupac</td>")
    red = html[pocetak:html.index("</tr>", pocetak)]
    assert "<td>100.00</td>" in red
    assert "<td>120.00</td>" in red


def test_izjava_ne_moze_smanjiti_ugovor_ispod_izdanih_dispozicija(client: TestClient) -> None:
    kupac_id = _novi_kupac("Izjave granica", "410")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    _nova_dispozicija(client, kupac_id, "D-IZJAVE-GRANICA", 80, ugovor_id)

    odgovor = client.post(
        f"/radni/ugovori/{ugovor_id}/izjave/novo",
        data={"iznos": "-50", "datum": "2026-02-01", "napomena": "Prebaceno drugome"},
        follow_redirects=False,
    )
    assert odgovor.status_code == 400, odgovor.text
    assert "ispod ve" in odgovor.text
    assert 'value="-50"' in odgovor.text
    assert "Prebaceno drugome" in odgovor.text
    assert db.fetch_one("SELECT COUNT(*) AS broj FROM izjava")["broj"] == 0


def test_dispozicije_crveno_oznacavaju_blokiranog_kupca(client: TestClient) -> None:
    kupac_id = _novi_kupac("Crveni dis kupac", "411")
    _nova_dispozicija(client, kupac_id, "D-CRVENI", 5)

    odgovor = client.post(
        "/radni/blokade/novo",
        data={
            "kupac_id": str(kupac_id),
            "korisnik_id": str(_id("korisnik:komercijala")),
            "datum": "2026-02-01",
            "blokada_od": "2026-02-01",
        },
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text

    html = client.get("/radni", params={"sekcija": "dispozicije"}).text
    pocetak = html.index('id="rad-dispozicije"')
    kraj = html.index('id="rad-otpreme"')
    panel = html[pocetak:kraj]

    assert 'class="blokiran-redak"' in panel
    assert "BLOKIRAN" in panel


def test_sumarija_filterira_preostalo_i_sortira_dispozicije(client: TestClient) -> None:
    kupac_mala = _novi_kupac("Sort Kupac A", "420")
    kupac_velika = _novi_kupac("Sort Kupac B", "421")
    dis_mala = _nova_dispozicija(client, kupac_mala, "D-MALA", 10)
    dis_velika = _nova_dispozicija(client, kupac_velika, "D-VELIKA", 10)
    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-MALA", dis_mala, 9.9),
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-VELIKA", dis_velika, 5),
        follow_redirects=False,
    ).status_code == 303

    client.post("/odjava", follow_redirects=False)
    assert client.post("/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False).status_code == 303

    html = client.get(
        "/radni", params={"sekcija": "dispozicije", "dis_min_kolicina": "1.5"}
    ).text
    panel = html[html.index('id="rad-dispozicije"'):html.index('id="rad-otpreme"')]
    assert "D-MALA" not in panel
    assert "D-VELIKA" in panel

    html = client.get(
        "/radni", params={"sekcija": "dispozicije", "dis_sort": "kupac", "dis_smjer": "desc"}
    ).text
    panel = html[html.index('id="rad-dispozicije"'):html.index('id="rad-otpreme"')]
    tablica = panel.split("<tbody>", 1)[1]
    assert tablica.index("Sort Kupac B") < tablica.index("Sort Kupac A")


def test_sumarija_filterira_kolicinu_i_vidi_sumariju_u_popratnicama(client: TestClient) -> None:
    kupac = _novi_kupac("Popratnice filter", "422")
    dispozicija = _nova_dispozicija(client, kupac, "D-POPRATNICE", 20)
    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-SITNA", dispozicija, 0.05),
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-VELIKA-OTP", dispozicija, 5),
        follow_redirects=False,
    ).status_code == 303

    client.post("/odjava", follow_redirects=False)
    assert client.post("/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False).status_code == 303

    html = client.get(
        "/radni", params={"sekcija": "otpreme", "otp_min_kolicina": "1.5"}
    ).text
    panel = html[html.index('id="rad-otpreme"'):]
    assert "P-SITNA" not in panel
    assert "P-VELIKA-OTP" in panel
    assert "Šumarija" in panel
    assert "Vrsta/klasa" in panel


@pytest.mark.parametrize(
    ("kljuc", "prefiks", "sort"),
    [
        ("ugovori", "ug", "ugovor_plus_izjave"),
        ("dispozicije", "dis", "datum"),
        ("otpreme", "otp", "sumarija"),
        ("blokade", "blk", "oib"),
    ],
)
def test_sortiranje_svih_kolona_za_admin_komercijalu_i_voditelja(
    client: TestClient, kljuc: str, prefiks: str, sort: str
) -> None:
    odgovor = client.get(
        "/radni", params={"sekcija": kljuc, f"{prefiks}_sort": sort, f"{prefiks}_smjer": "desc"}
    )
    assert odgovor.status_code == 200, odgovor.text
    assert f"{prefiks}_sort={sort}" in odgovor.text


def test_neispravan_sort_ne_puca(client: TestClient) -> None:
    odgovor = client.get(
        "/radni", params={"sekcija": "dispozicije", "dis_sort": "nepostojeca", "dis_smjer": "desc"}
    )
    assert odgovor.status_code == 200


def test_ispis_pdf_samo_vidljivi_redovi(client: TestClient) -> None:
    kupac_mala = _novi_kupac("PDF Kupac A", "430")
    kupac_velika = _novi_kupac("PDF Kupac B", "431")
    dis_mala = _nova_dispozicija(client, kupac_mala, "D-PDF-MALA", 10)
    dis_velika = _nova_dispozicija(client, kupac_velika, "D-PDF-VELIKA", 10)
    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-PDF-MALA", dis_mala, 9.9),
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-PDF-VELIKA", dis_velika, 5),
        follow_redirects=False,
    ).status_code == 303

    client.post("/odjava", follow_redirects=False)
    assert client.post("/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False).status_code == 303

    odgovor = client.get(
        "/radni/dispozicije/ispis-pdf",
        params={
            "sekcija": "dispozicije",
            "dis_min_kolicina": "1.5",
            "dis_sort": "kupac",
            "dis_smjer": "desc",
        },
    )
    assert odgovor.status_code == 200, odgovor.text
    assert odgovor.headers["content-type"].startswith("application/pdf")
    assert odgovor.headers["content-disposition"].startswith("inline;")
    assert "attachment" not in odgovor.headers["content-disposition"].lower()
    assert odgovor.content.startswith(b"%PDF")
    assert b"Ispis:" in odgovor.content
    assert b"Ispis dispozicija" in odgovor.content

    zahtjev = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "server": ("testserver", 80),
            "path": "/",
            "headers": [],
            "query_string": b"dis_min_kolicina=1.5&dis_sort=kupac&dis_smjer=desc",
        }
    )
    redovi = radni._dispozicije_za_ispis(
        zahtjev,
        {
            "uloga": "sumarija",
            "sumarija_id": _id("sumarija:JA"),
            "sumarija_naziv": "Jastrebarsko",
        },
    )
    assert [red["broj"] for red in redovi] == ["D-PDF-VELIKA"]


def test_gumb_za_ispis_pdf_nosi_aktivne_filtere(client: TestClient) -> None:
    html = client.get(
        "/radni",
        params={
            "sekcija": "dispozicije",
            "dis_min_kolicina": "1.5",
            "dis_sort": "kupac",
            "dis_smjer": "desc",
        },
    ).text
    panel = html[html.index('id="rad-dispozicije"'):html.index('id="rad-otpreme"')]
    assert "Ispis u PDF" in panel
    assert 'target="_blank"' in panel
    assert "dis_min_kolicina=1.5" in panel
    assert "dis_sort=kupac" in panel


def test_pdf_wrap_cuva_cijeli_tekst_vrste_klase_i_kupca() -> None:
    vrsta = "JELA / SMREKA-Ogrjev BUKVA GRAB-PR"
    kupac = "Pilana Ostrna vl. Cvijanović Martin i Cvijanović Boris"
    linije_vrste = radni._wrap_za_pdf(vrsta, "Vera", 9, 135)
    linije_kupca = radni._wrap_za_pdf(kupac, "Vera", 9, 165)
    assert "".join(linije_vrste).replace(" ", "") == vrsta.replace(" ", "")
    assert "".join(linije_kupca).replace(" ", "") == kupac.replace(" ", "")


def test_pdf_je_okomiti_i_oznacava_stop_kod_broja_dispozicije(client: TestClient) -> None:
    kupac = _novi_kupac("STOP PDF Kupac", "433")
    _nova_dispozicija(client, kupac, "D-PDF-STOP", 10)
    with db.connect() as conn:
        with db.transaction(conn):
            conn.execute(
                "UPDATE kupac SET blokiran = 1, blokada_od = ?, blokada_razlog = ? WHERE id = ?",
                (date.today().isoformat(), "TEST STOP", kupac),
            )

    odgovor = client.get("/radni/dispozicije/ispis-pdf")
    assert odgovor.status_code == 200, odgovor.text
    assert b"595.2756 841.8898" in odgovor.content
    assert b"STOP" in odgovor.content


def test_jn_gumb_za_ispis_pdf_nosi_aktivne_filtere(client: TestClient) -> None:
    html = client.get(
        "/radni",
        params={
            "sekcija": "javno_nadmetanje",
            "jnk_pretraga": "JN 2026 44",
            "jnk_status": "otvorena",
        },
    ).text
    panel = html[html.index('id="rad-javno_nadmetanje"'):html.index('id="rad-jn_popratnice"')]
    assert "Ispis u PDF" in panel
    assert 'target="_blank"' in panel
    assert 'aria-label="Ispis JN_dispozicija u PDF"' in panel
    assert "jnk_pretraga=JN+2026+44" in panel
    assert "jnk_status=otvorena" in panel


def test_ispis_jn_pdf_ima_broj_nadmetanja_i_samo_vlastitu_sumariju(
    client: TestClient,
) -> None:
    kupac_ja = _novi_kupac("PDF JN JA", "440")
    kupac_jb = _novi_kupac("PDF JN JB", "441")
    jn_ja = _novi_jn(client, kupac_ja, "JN 2026 44", sumarija_kod="JA")
    jn_jb = _novi_jn(client, kupac_jb, "JN 2026 45", sumarija_kod="JB")
    _nova_jn_dispozicija(client, jn_ja, "JD-PDF-JA", 10, napomena="Rucna napomena JA")
    _nova_jn_dispozicija(client, jn_jb, "JD-PDF-JB", 10, napomena="Rucna napomena JB")

    _prijavi(client, "JA")
    odgovor = client.get(
        "/radni/javno_nadmetanje/ispis-pdf",
        params={"jnk_pretraga": "JN 2026 44", "jnk_status": "otvorena"},
    )
    assert odgovor.status_code == 200, odgovor.text
    assert odgovor.headers["content-type"].startswith("application/pdf")
    assert odgovor.headers["content-disposition"].startswith("inline;")
    assert "attachment" not in odgovor.headers["content-disposition"].lower()
    assert odgovor.content.startswith(b"%PDF")
    assert b"Ispis:" in odgovor.content
    assert b"JN 2026 44" in odgovor.content
    assert b"JD-PDF-JA" in odgovor.content
    assert b"Napomena" in odgovor.content
    assert b"Rucna" in odgovor.content
    assert b"JN 2026 45" not in odgovor.content
    assert b"JD-PDF-JB" not in odgovor.content

    zahtjev_ja = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "server": ("testserver", 80),
            "path": "/",
            "headers": [],
            "query_string": b"jnk_pretraga=JN+2026+44",
        }
    )
    redovi_ja = radni._jn_dispozicije_za_ispis(
        zahtjev_ja,
        {
            "uloga": "sumarija",
            "sumarija_id": _id("sumarija:JA"),
            "sumarija_naziv": "Jastrebarsko",
        },
    )
    assert [red.get("napomena") for red in redovi_ja] == ["Rucna napomena JA"]

    zahtjev = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "server": ("testserver", 80),
            "path": "/",
            "headers": [],
            "query_string": b"jnk_status=otvorena",
        }
    )
    redovi = radni._jn_dispozicije_za_ispis(
        zahtjev,
        {
            "uloga": "sumarija",
            "sumarija_id": _id("sumarija:JA"),
            "sumarija_naziv": "Jastrebarsko",
        },
    )
    assert [red["jn_broj"] for red in redovi] == ["JN 2026 44"]


def test_jn_ispis_helper_sumarija_ne_moze_overrideati_sumariju(
    client: TestClient,
) -> None:
    kupac = _novi_kupac("PDF JN Override", "442")
    jn_ja = _novi_jn(client, kupac, "JN 2026 46", sumarija_kod="JA")
    _nova_jn_dispozicija(client, jn_ja, "JD-PDF-OVERRIDE", 5)
    zahtjev = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "server": ("testserver", 80),
            "path": "/",
            "headers": [],
            "query_string": f"jnk_sumarija_id={_id('sumarija:JB')}".encode(),
        }
    )
    redovi = radni._jn_dispozicije_za_ispis(
        zahtjev,
        {
            "uloga": "sumarija",
            "sumarija_id": _id("sumarija:JA"),
            "sumarija_naziv": "Jastrebarsko",
        },
    )
    assert [red["broj"] for red in redovi] == ["JD-PDF-OVERRIDE"]


def test_jn_ispis_helper_adm_potuje_filter_sumarije(client: TestClient) -> None:
    kupac_ja = _novi_kupac("PDF JN ADM JA", "443")
    kupac_jb = _novi_kupac("PDF JN ADM JB", "444")
    jn_ja = _novi_jn(client, kupac_ja, "JN 2026 47", sumarija_kod="JA")
    jn_jb = _novi_jn(client, kupac_jb, "JN 2026 48", sumarija_kod="JB")
    _nova_jn_dispozicija(client, jn_ja, "JD-PDF-ADM-JA", 5)
    _nova_jn_dispozicija(client, jn_jb, "JD-PDF-ADM-JB", 5)
    zahtjev = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "server": ("testserver", 80),
            "path": "/",
            "headers": [],
            "query_string": f"jnk_sumarija_id={_id('sumarija:JB')}".encode(),
        }
    )
    redovi = radni._jn_dispozicije_za_ispis(zahtjev, {"uloga": "admin"})
    assert [red["jn_broj"] for red in redovi] == ["JN 2026 48"]


def test_ispis_jn_pdf_bez_rezultata_ima_poruku(client: TestClient) -> None:
    odgovor = client.get(
        "/radni/javno_nadmetanje/ispis-pdf",
        params={"jnk_pretraga": "NEMA-TAKVOG"},
    )
    assert odgovor.status_code == 200, odgovor.text
    assert b"Nema JN dispozicija za odabrane filtere." in odgovor.content


def test_upload_otvaranje_i_brisanje_vise_pdf_dokumenata_uz_ugovor(
    client: TestClient,
) -> None:
    kupac = _novi_kupac("PDF Dokumenti Kupac", "460")
    ugovor = _novi_ugovor(client, kupac)
    dokumenti = [
        ("Ugovor sken.pdf", b"%PDF-1.4\nprvi dokument\n"),
        ("Prilog.pdf", b"%PDF-1.4\ndrugi dokument\n"),
    ]
    for naziv, sadrzaj in dokumenti:
        odgovor = client.post(
            f"/radni/ugovori/{ugovor}/dokumenti",
            files={"datoteka": (naziv, sadrzaj, "application/pdf")},
            follow_redirects=False,
        )
        assert odgovor.status_code == 303, odgovor.text

    with db.connect() as conn:
        redovi = conn.execute(
            "SELECT id, naziv, putanja FROM dokument WHERE ugovor_id = ? ORDER BY id",
            (ugovor,),
        ).fetchall()
    assert [red["naziv"] for red in redovi] == [naziv for naziv, _ in dokumenti]

    ugovori_html = client.get("/radni", params={"sekcija": "ugovori"}).text
    assert "Učitaj PDF" not in ugovori_html
    panel = ugovori_html[
        ugovori_html.index('id="rad-ugovori"'):ugovori_html.index('id="rad-dokumenti"')
    ]
    assert "<th>Dokumenti</th>" not in panel

    html = client.get(
        "/radni", params={"sekcija": "dokumenti", "dok_kupac_id": kupac}
    ).text
    assert "Dodaj PDF" in html
    for naziv, _ in dokumenti:
        assert naziv in html

    for red, (_, sadrzaj) in zip(redovi, dokumenti):
        putanja = radni._uploads_root() / red["putanja"]
        assert putanja.is_file()
        odgovor = client.get(f"/radni/dokumenti/{red['id']}")
        assert odgovor.status_code == 200, odgovor.text
        assert odgovor.headers["content-type"].startswith("application/pdf")
        assert odgovor.headers["content-disposition"].startswith("inline;")
        assert odgovor.content == sadrzaj

    prvi, drugi = redovi
    odgovor = client.post(
        f"/radni/dokumenti/{prvi['id']}/obrisi", follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text
    assert db.fetch_one("SELECT id FROM dokument WHERE id = ?", (prvi["id"],)) is None
    assert not (radni._uploads_root() / prvi["putanja"]).exists()
    assert db.fetch_one("SELECT id FROM dokument WHERE id = ?", (drugi["id"],)) is not None
    assert (radni._uploads_root() / drugi["putanja"]).is_file()


def test_upload_odbija_nepdf_i_nevaljanu_datoteku(client: TestClient) -> None:
    kupac = _novi_kupac("Krivi PDF Kupac", "461")
    ugovor = _novi_ugovor(client, kupac)

    odgovor = client.post(
        f"/radni/ugovori/{ugovor}/dokumenti",
        files={"datoteka": ("krivo.txt", b"%PDF-1.4\n", "text/plain")},
    )
    assert odgovor.status_code == 400
    assert "samo PDF" in odgovor.text

    odgovor = client.post(
        f"/radni/ugovori/{ugovor}/dokumenti",
        files={"datoteka": ("krivo.pdf", b"ovo nije pdf", "application/pdf")},
    )
    assert odgovor.status_code == 400
    assert "nije valjani PDF" in odgovor.text

    with db.connect() as conn:
        broj = conn.execute("SELECT COUNT(*) FROM dokument").fetchone()[0]
    assert broj == 0
    assert not list(radni._uploads_root().rglob("*"))


def test_dokumenti_zahtijevaju_prava_ugovora(client: TestClient) -> None:
    kupac = _novi_kupac("PDF Prava Kupac", "462")
    ugovor = _novi_ugovor(client, kupac)
    odgovor = client.post(
        f"/radni/ugovori/{ugovor}/dokumenti",
        files={"datoteka": ("ugovor.pdf", b"%PDF-1.4\n", "application/pdf")},
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one("SELECT id, putanja FROM dokument WHERE ugovor_id = ?", (ugovor,))
    assert red is not None
    putanja = radni._uploads_root() / red["putanja"]

    assert (
        client.post(
            "/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False
        ).status_code
        == 303
    )
    assert client.get(f"/radni/dokumenti/{red['id']}").status_code == 403
    assert (
        client.post(
            f"/radni/ugovori/{ugovor}/dokumenti",
            files={"datoteka": ("zabranjeno.pdf", b"%PDF-1.4\n", "application/pdf")},
        ).status_code
        == 403
    )
    assert (
        client.post(f"/radni/dokumenti/{red['id']}/obrisi").status_code == 403
    )
    assert db.fetch_one("SELECT id FROM dokument WHERE id = ?", (red["id"],)) is not None
    assert putanja.is_file()


def test_upload_i_brisanje_dokumenta_pisu_u_audit(client: TestClient) -> None:
    kupac = _novi_kupac("PDF Audit Kupac", "463")
    ugovor = _novi_ugovor(client, kupac)
    odgovor = client.post(
        f"/radni/ugovori/{ugovor}/dokumenti",
        files={"datoteka": ("audit.pdf", b"%PDF-1.4\n", "application/pdf")},
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one("SELECT id FROM dokument WHERE ugovor_id = ?", (ugovor,))
    assert red is not None

    with db.connect() as conn:
        zapisi = conn.execute(
            "SELECT radnja, opis FROM audit WHERE entitet = 'dokument' ORDER BY id"
        ).fetchall()
    assert [(red["radnja"], red["opis"]) for red in zapisi] == [
        ("upload", "audit.pdf")
    ]

    odgovor = client.post(
        f"/radni/dokumenti/{red['id']}/obrisi", follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text
    with db.connect() as conn:
        radnje = [
            red["radnja"]
            for red in conn.execute(
                "SELECT radnja FROM audit WHERE entitet = 'dokument' ORDER BY id"
            ).fetchall()
        ]
    assert radnje == ["upload", "brisanje"]


def test_gumb_filtriraj_je_istaknut(client: TestClient) -> None:
    html = client.get("/radni").text
    assert 'href="/static/app.css"' in html
    css = client.get("/static/app.css").text
    assert '.radni .filter button[type="submit"]' in css
    assert "background: #1d5fa8" in css


def test_tab_dokumenta_grupira_pdfove_po_kupcu_i_ugovoru(client: TestClient) -> None:
    kupac = _novi_kupac("Bašići", "464")
    ugovor = _novi_ugovor(client, kupac, 150)
    nazivi = ["Ugovor.pdf", "Prilog A.pdf", "Prilog B.pdf"]
    for naziv in nazivi:
        odgovor = client.post(
            f"/radni/ugovori/{ugovor}/dokumenti",
            files={"datoteka": (naziv, b"%PDF-1.4\n", "application/pdf")},
            follow_redirects=False,
        )
        assert odgovor.status_code == 303, odgovor.text

    html = client.get(
        "/radni", params={"sekcija": "dokumenti", "dok_kupac_id": kupac}
    ).text
    assert 'id="rad-dokumenti" class="panel aktivan"' in html
    panel = html[
        html.index('id="rad-dokumenti"'):html.index('id="rad-dispozicije"')
    ]
    assert "Bašići" in panel
    assert "3 PDF-ova" in panel
    for naziv in nazivi:
        assert naziv in panel
    assert panel.count("/radni/dokumenti/") >= len(nazivi)
    assert f"/radni/ugovori/{ugovor}/dokumenti" in panel


def test_jn_stanje_zbroji_otpreme_i_oznaci_prekoraceni_rok(client: TestClient) -> None:
    kupac_id = _novi_kupac("JN Kupac", "401")
    staro = (date.today() - timedelta(days=20)).isoformat()
    jn_staro_id = _novi_jn(
        client, kupac_id, "JN 26-10", datum_otvaranja=staro, placeno="NE"
    )
    jn_placeno_id = _novi_jn(client, kupac_id, "JN 26-10-P", placeno="DA")
    jd_id = _nova_jn_dispozicija(client, jn_placeno_id, "JD-10", 10)

    _prijavi(client, "ADM")
    odgovor = client.post(
        "/radni/javno_nadmetanje/novo",
        data=_jn_dispozicija_podaci(jn_staro_id, "JD-11", 5),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Rok od 15 dana" in odgovor.text
    assert db.count_rows("dispozicija") == 1

    client.post("/odjava", follow_redirects=False)
    assert client.post(
        "/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False
    ).status_code == 303
    odgovor = client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-JD-10", jd_id, 4),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text

    client.post("/odjava", follow_redirects=False)
    assert client.post(
        "/prijava", data={"kod": "ADM", "pin": "1234"}, follow_redirects=False
    ).status_code == 303
    html = client.get("/radni?sekcija=jn").text
    panel = html[html.index('id="rad-jn"'):html.index('id="rad-dispozicije"')]
    assert "JN 26-10" in panel
    assert "JN 26-10-P" in panel
    assert "ROK ISTEKAO" in panel
    assert "jn-neplaceno-redak" in panel
    assert "JD-10" in panel
    assert "10.00" in panel
    assert "4.00" in panel
    assert "6.00" in panel
    red = db.fetch_one(
        """
        SELECT javna_nabava, jn_id, status FROM dispozicija WHERE id = ?
        """,
        (jd_id,),
    )
    assert red == {"javna_nabava": 1, "jn_id": jn_placeno_id, "status": "otvorena"}


def test_jn_dispozicija_se_zatvara_samo_na_nulu(client: TestClient) -> None:
    kupac_id = _novi_kupac("JN Nula", "402")
    jn_id = _novi_jn(client, kupac_id, "JN 26-11", placeno="DA")
    jd_id = _nova_jn_dispozicija(client, jn_id, "JD-12", 12)

    client.post("/odjava", follow_redirects=False)
    assert client.post(
        "/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False
    ).status_code == 303
    odgovor = client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-JD-12", jd_id, 12),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    red = db.fetch_one(
        "SELECT status, kolicina FROM dispozicija WHERE id = ?", (jd_id,)
    )
    assert red == {"status": "zatvorena", "kolicina": 12.0}
    otpremljeno = db.fetch_one(
        "SELECT COALESCE(SUM(kolicina), 0) AS broj FROM otprema WHERE dispozicija_id = ?",
        (jd_id,),
    )
    assert otpremljeno["broj"] == 12.0


def test_sumarija_vidi_samo_svoje_jn_dispozicije(client: TestClient) -> None:
    kupac_jd = _novi_kupac("Drežnica JN", "403")
    kupac_jb = _novi_kupac("Jasenak JN", "404")
    jn_jd = _novi_jn(client, kupac_jd, "JN 26-12", sumarija_kod="JA")
    jn_jb = _novi_jn(client, kupac_jb, "JN 26-13", sumarija_kod="JB")
    jd_jd = _nova_jn_dispozicija(client, jn_jd, "JD-13", 8)
    jd_jb = _nova_jn_dispozicija(client, jn_jb, "JD-14", 9)

    odgovor = client.post(
        "/radni/jn/novo",
        data=_jn_podaci(kupac_jd, "JN 26-14"),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303

    client.post("/odjava", follow_redirects=False)
    assert client.post(
        "/prijava", data={"kod": "JA", "pin": "1234"}, follow_redirects=False
    ).status_code == 303
    html = client.get("/radni?sekcija=javno_nadmetanje").text
    panel = html[
        html.index('id="rad-javno_nadmetanje"'):html.index('id="rad-jn_popratnice"')
    ]
    assert 'data-tab="rad-javno_nadmetanje"' in html
    assert 'data-tab="rad-jn"' not in html
    assert "JD-13" in panel
    assert "JD-14" not in panel
    assert db.fetch_one("SELECT id FROM dispozicija WHERE id = ?", (jd_jd,)) is not None
    assert db.fetch_one("SELECT id FROM dispozicija WHERE id = ?", (jd_jb,)) is not None


def test_sumarija_ne_moze_kreirati_centralni_jn(client: TestClient) -> None:
    kupac_id = _novi_kupac("JN Prava", "405")
    client.post("/odjava", follow_redirects=False)
    assert client.post(
        "/prijava", data={"kod": "JB", "pin": "1234"}, follow_redirects=False
    ).status_code == 303
    odgovor = client.post(
        "/radni/jn/novo",
        data=_jn_podaci(kupac_id, "JN 26-15", sumarija_kod="JB"),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "JN_STANJE mogu pisati" in odgovor.text
    assert db.count_rows("jn") == 0


def test_jn_rucni_unos_kupca_kreira_novi_zapis(client: TestClient) -> None:
    podaci = _jn_podaci(0, "JN 26-16")
    podaci["kupac_id"] = "Novi ručni kupac"
    odgovor = client.post(
        "/radni/jn/novo", data=podaci, follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text

    kupac = db.fetch_one("SELECT * FROM kupac WHERE naziv = ?", ("Novi ručni kupac",))
    assert kupac is not None
    assert kupac["oib"] is None
    jn = db.fetch_one("SELECT kupac_id FROM jn WHERE broj = ?", ("JN 26-16",))
    assert jn is not None
    assert jn["kupac_id"] == kupac["id"]
    audit = db.fetch_one(
        """
        SELECT COUNT(*) AS broj FROM audit
        WHERE entitet = 'kupac' AND entitet_id = ? AND radnja = 'kreiranje'
        """,
        (kupac["id"],),
    )
    assert audit["broj"] == 1


def test_jn_kupac_se_prepoznaje_po_nazivu_bez_dijakritika(client: TestClient) -> None:
    kupac_id = _novi_kupac("Postojeći kupac", "406")
    podaci = _jn_podaci(0, "JN 26-17")
    podaci["kupac_id"] = "postojeci kupac"
    odgovor = client.post(
        "/radni/jn/novo", data=podaci, follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text

    broj = db.fetch_one(
        """
        SELECT COUNT(*) AS broj FROM kupac
        WHERE norm_tekst(naziv) = norm_tekst(?)
        """,
        ("Postojeći kupac",),
    )["broj"]
    assert broj == 1
    jn = db.fetch_one("SELECT kupac_id FROM jn WHERE broj = ?", ("JN 26-17",))
    assert jn is not None
    assert jn["kupac_id"] == kupac_id


def test_jn_forma_nudi_kupce_i_rucni_unos(client: TestClient) -> None:
    html = client.get("/radni?sekcija=jn&novo=1").text
    assert 'id="obrazak-jn-novi-kupac_id"' in html
    assert 'list="obrazak-jn-novi-kupac_id-popis"' in html
    assert "<datalist" in html
    assert "novi naziv se sprema kao novi kupac" in html


def test_jn_dispozicija_prihvaca_kupca_iz_dataliste(client: TestClient) -> None:
    kupac_id = _novi_kupac("Kupac iz JN", "407")
    jn_id = _novi_jn(client, kupac_id, "JN 26-18")
    _prijavi(client, "ADM")
    html = client.get("/radni?sekcija=javno_nadmetanje&novo=1").text
    assert 'data-kupac-naziv="Kupac iz JN (407)"' in html

    podaci = _jn_dispozicija_podaci(jn_id, "JD-20", 3)
    podaci["kupac_id"] = "Kupac iz JN (407)"
    odgovor = client.post(
        "/radni/javno_nadmetanje/novo", data=podaci, follow_redirects=False
    )
    assert odgovor.status_code == 303, odgovor.text
    dispozicija = db.fetch_one(
        "SELECT kupac_id FROM dispozicija WHERE broj = ?", ("JD-20",)
    )
    assert dispozicija is not None
    assert dispozicija["kupac_id"] == kupac_id
    broj = db.fetch_one(
        """
        SELECT COUNT(*) AS broj FROM kupac
        WHERE norm_tekst(naziv) = norm_tekst(?)
        """,
        ("Kupac iz JN",),
    )["broj"]
    assert broj == 1


def test_admin_pise_jn_dispoziciju_a_ne_jn_popratnicu(client: TestClient) -> None:
    kupac_id = _novi_kupac("JN Prava Admin", "410")
    jn_id = _novi_jn(client, kupac_id, "JN 26-19")
    jd_id = _nova_jn_dispozicija(client, jn_id, "JD-21", 6)
    broj_dispozicija = db.count_rows("dispozicija")
    broj_otprema = db.count_rows("otprema")

    odgovor = client.post(
        "/radni/javno_nadmetanje/novo",
        data=_jn_dispozicija_podaci(jn_id, "JD-22", 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    assert db.count_rows("dispozicija") == broj_dispozicija + 1

    odgovor = client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-ADM-JN", jd_id, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "JN popratnice upisuje matična šumarija." in odgovor.text
    assert db.count_rows("otprema") == broj_otprema


def test_sumarija_ne_moze_pisati_jn_dispoziciju(client: TestClient) -> None:
    kupac = _novi_kupac("JN Prava Šumarija", "423")
    jn_id = _novi_jn(client, kupac, "JN 26-29", sumarija_kod="JA")
    broj_dispozicija = db.count_rows("dispozicija")

    _prijavi(client, "JA")
    odgovor = client.post(
        "/radni/javno_nadmetanje/novo",
        data=_jn_dispozicija_podaci(jn_id, "JD-33", 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "JN dispozicije upisuje VOD, KOM ili ADM." in odgovor.text
    assert db.count_rows("dispozicija") == broj_dispozicija


def test_sumarija_jb_ne_moze_unijeti_jn_popratnicu_ja(client: TestClient) -> None:
    kupac_ja = _novi_kupac("JN JA Tuđa", "411")
    jn_ja = _novi_jn(client, kupac_ja, "JN 26-20", sumarija_kod="JA")
    jd_ja = _nova_jn_dispozicija(client, jn_ja, "JD-23", 10)

    _prijavi(client, "JB")
    odgovor = client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-JB-JA", jd_ja, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Odabrana JN dispozicija nije dostupna." in odgovor.text
    assert db.count_rows("otprema") == 0


def test_jn_popratnice_izbornik_samo_vlastite_jn_dispozicije(client: TestClient) -> None:
    kupac_ja = _novi_kupac("JN Izbornik JA", "412")
    kupac_jb = _novi_kupac("JN Izbornik JB", "413")
    jn_ja = _novi_jn(client, kupac_ja, "JN 26-21", sumarija_kod="JA")
    jn_jb = _novi_jn(client, kupac_jb, "JN 26-22", sumarija_kod="JB")
    jd_ja = _nova_jn_dispozicija(client, jn_ja, "JD-24", 5)
    jd_jb = _nova_jn_dispozicija(client, jn_jb, "JD-25", 5)

    _prijavi(client, "JA")
    html = client.get("/radni?sekcija=jn_popratnice&novo=1").text
    panel = html[
        html.index('id="rad-jn_popratnice"'):html.index('id="rad-otpreme"')
    ]
    assert 'id="obrazak-jn_popratnice-novi-dispozicija_id"' in panel
    assert f'value="{jd_ja}"' in panel
    assert f'value="{jd_jb}"' not in panel
    assert "JD-24" in panel
    assert "JD-25" not in panel


def test_jn_popratnice_odvojene_od_obicnih_popratnica(client: TestClient) -> None:
    kupac = _novi_kupac("JN Odvojeni", "414")
    dispozicija = _nova_dispozicija(client, kupac, "D-OTP-JN", 20)
    jn_id = _novi_jn(client, kupac, "JN 26-23")
    jd_id = _nova_jn_dispozicija(client, jn_id, "JD-26", 20)

    _prijavi(client, "JA")
    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-OBICNA", dispozicija, 1),
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-JNOVA", jd_id, 1),
        follow_redirects=False,
    ).status_code == 303

    html = client.get("/radni?sekcija=otpreme").text
    panel = html[html.index('id="rad-otpreme"'):]
    assert "P-OBICNA" in panel
    assert "P-JNOVA" not in panel

    html = client.get("/radni?sekcija=jn_popratnice").text
    panel = html[
        html.index('id="rad-jn_popratnice"'):html.index('id="rad-otpreme"')
    ]
    assert "P-JNOVA" in panel
    assert "P-OBICNA" not in panel


def test_jn_popratnice_filter_i_sort(client: TestClient) -> None:
    kupac_a = _novi_kupac("JNP Kupac A", "415")
    kupac_b = _novi_kupac("JNP Kupac B", "416")
    jn_a = _novi_jn(client, kupac_a, "JN 26-24", sumarija_kod="JA")
    jn_b = _novi_jn(client, kupac_b, "JN 26-25", sumarija_kod="JA")
    jd_a = _nova_jn_dispozicija(client, jn_a, "JD-27", 10)
    jd_b = _nova_jn_dispozicija(client, jn_b, "JD-28", 10)

    _prijavi(client, "JA")
    assert client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-JNP-MALA", jd_a, 0.05),
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-JNP-VELIKA", jd_b, 5),
        follow_redirects=False,
    ).status_code == 303

    def _panel(odgovor) -> str:
        tekst = odgovor.text
        return tekst[
            tekst.index('id="rad-jn_popratnice"'):tekst.index('id="rad-otpreme"')
        ]

    filtrirano = _panel(client.get("/radni?sekcija=jn_popratnice&jnp_min_kolicina=1.5"))
    assert "P-JNP-MALA" not in filtrirano
    assert "P-JNP-VELIKA" in filtrirano

    sortirano = _panel(
        client.get("/radni?sekcija=jn_popratnice&jnp_sort=kupac&jnp_smjer=desc")
    )
    tablica = sortirano.split("<tbody>", 1)[1]
    assert tablica.index("JNP Kupac B") < tablica.index("JNP Kupac A")

    pretraga = _panel(client.get("/radni?sekcija=jn_popratnice&jnp_pretraga=P-JNP-VELIKA"))
    assert "P-JNP-VELIKA" in pretraga
    assert "P-JNP-MALA" not in pretraga

    assert client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-JNP-PONISTENA", jd_a, 1, ponistena=True),
        follow_redirects=False,
    ).status_code == 303
    ponistene = _panel(client.get("/radni?sekcija=jn_popratnice&jnp_ponistena=1"))
    assert "P-JNP-PONISTENA" in ponistene
    assert "P-JNP-VELIKA" not in ponistene
    aktivne = _panel(client.get("/radni?sekcija=jn_popratnice&jnp_ponistena=0"))
    assert "P-JNP-VELIKA" in aktivne
    assert "P-JNP-PONISTENA" not in aktivne

    with db.connect() as conn:
        with db.transaction(conn):
            for redni in range(21):
                conn.execute(
                    """
                    INSERT INTO otprema
                        (broj_popratnice, sumarija_id, dispozicija_id, datum, kolicina, napomena, ponistena)
                    VALUES (?, ?, ?, ?, ?, '', 0)
                    """,
                    (
                        f"P-JNP-STR-{redni:02d}",
                        _id("sumarija:JA"),
                        jd_b,
                        "2026-01-16",
                        0.01,
                    ),
                )

    stranice = _panel(client.get("/radni?sekcija=jn_popratnice&jnp_sort=kupac"))
    assert "stranica 1 / 2" in stranice
    assert "stranica=2" in stranice
    assert "jnp_sort=kupac" in stranice


def test_sumarija_jb_ne_moze_izmijeniti_ni_obrisati_jn_popratnicu_ja(client: TestClient) -> None:
    kupac = _novi_kupac("JN Tuđa JA", "417")
    jn_id = _novi_jn(client, kupac, "JN 26-26", sumarija_kod="JA")
    jd_id = _nova_jn_dispozicija(client, jn_id, "JD-29", 10)

    _prijavi(client, "JA")
    assert client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-JA-VLASNISTVO", jd_id, 2),
        follow_redirects=False,
    ).status_code == 303
    otprema = db.fetch_one(
        "SELECT * FROM otprema WHERE broj_popratnice = ?", ("P-JA-VLASNISTVO",)
    )
    assert otprema is not None
    prije = dict(otprema)
    broj_audit = db.count_rows("audit")

    _prijavi(client, "JB")
    odgovor = client.post(
        f"/radni/jn_popratnice/{otprema['id']}/izmijeni",
        data=_otprema_podaci("P-JB-IZMJENA", jd_id, 3),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Ova JN popratnica pripada drugoj šumariji." in odgovor.text

    odgovor = client.post(
        f"/radni/jn_popratnice/{otprema['id']}/obrisi",
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Ova JN popratnica pripada drugoj šumariji." in odgovor.text

    assert dict(
        db.fetch_one("SELECT * FROM otprema WHERE id = ?", (otprema["id"],))
    ) == prije
    assert db.count_rows("audit") == broj_audit


@pytest.mark.parametrize("kod", ["KOM", "VOD"])
def test_komercijala_i_voditelj_pisu_jn_dispoziciju_a_ne_jn_popratnicu(
    client: TestClient, kod: str
) -> None:
    kupac = _novi_kupac(f"JN Prava {kod}", "418")
    jn_id = _novi_jn(client, kupac, "JN 26-27", sumarija_kod="JA")
    jd_id = _nova_jn_dispozicija(client, jn_id, "JD-30", 5)
    broj_dispozicija = db.count_rows("dispozicija")
    broj_otprema = db.count_rows("otprema")

    _prijavi(client, kod)
    odgovor = client.post(
        "/radni/javno_nadmetanje/novo",
        data=_jn_dispozicija_podaci(jn_id, "JD-31", 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text
    assert db.count_rows("dispozicija") == broj_dispozicija + 1

    odgovor = client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-NE-DOZVOLJENO", jd_id, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "JN popratnice upisuje matična šumarija." in odgovor.text
    assert db.count_rows("otprema") == broj_otprema


def test_cross_type_popratnice_su_odbijene(client: TestClient) -> None:
    kupac = _novi_kupac("Cross Tip", "419")
    obicna = _nova_dispozicija(client, kupac, "D-CROSS", 10)
    jn_id = _novi_jn(client, kupac, "JN 26-28", sumarija_kod="JA")
    jd_id = _nova_jn_dispozicija(client, jn_id, "JD-32", 10)

    _prijavi(client, "JA")
    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-CROSS-JN", jd_id, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Odabrana dispozicija je JN dispozicija." in odgovor.text

    odgovor = client.post(
        "/radni/jn_popratnice/novo",
        data=_otprema_podaci("P-CROSS-OBICNA", obicna, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "Odabrana JN dispozicija nije dostupna." in odgovor.text
    assert db.count_rows("otprema") == 0


@pytest.mark.parametrize("kod", ["ADM", "KOM", "VOD"])
def test_pocetni_tab_poslovodstva_je_dispozicije(client: TestClient, kod: str) -> None:
    _prijavi(client, kod)

    html = client.get("/radni").text
    assert 'id="rad-dispozicije" class="panel aktivan"' in html
    assert 'id="rad-ugovori" class="panel aktivan"' not in html

    html = client.get("/radni", params={"sekcija": "ugovori"}).text
    assert 'id="rad-ugovori" class="panel aktivan"' in html


@pytest.mark.parametrize("kod", ["ADM", "KOM", "VOD"])
def test_pocetni_tab_dispozicije_prikazuje_najnoviji_datum_prvi(
    client: TestClient, kod: str
) -> None:
    _prijavi(client, kod)
    kupac = _novi_kupac("Start Dispozicije", "450")
    ugovor_id = _novi_ugovor(client, kupac, 100)
    stari = _dispozicija_podaci(kupac, "D-START-STARI", 5, ugovor_id)
    stari["datum_izdavanja"] = "2026-01-01"
    novi = _dispozicija_podaci(kupac, "D-START-NOVI", 5, ugovor_id)
    novi["datum_izdavanja"] = "2026-11-27"
    for podaci in (stari, novi):
        odgovor = client.post(
            "/radni/dispozicije/novo", data=podaci, follow_redirects=False
        )
        assert odgovor.status_code == 303, odgovor.text

    html = client.get("/radni").text
    panel = html[html.index('id="rad-dispozicije"'):html.index('id="rad-javno_nadmetanje"')]
    tablica = panel.split("<tbody>", 1)[1]
    assert tablica.index("D-START-NOVI") < tablica.index("D-START-STARI")


@pytest.mark.parametrize(
    ("kljuc", "prefiks", "sort"),
    [
        ("dokumenti", "dok", "pdf"),
        ("jn", "jn", "datum"),
        ("javno_nadmetanje", "jnk", "status"),
    ],
)
def test_novi_tabovi_imaju_link_za_sortiranje(
    client: TestClient, kljuc: str, prefiks: str, sort: str
) -> None:
    odgovor = client.get(
        "/radni",
        params={"sekcija": kljuc, f"{prefiks}_sort": sort, f"{prefiks}_smjer": "desc"},
    )
    assert odgovor.status_code == 200, odgovor.text
    assert f"{prefiks}_sort={sort}" in odgovor.text


def test_dokumenti_sortiraju_po_kupcu(client: TestClient) -> None:
    _novi_kupac("Sort Dok A", "451a")
    _novi_kupac("Sort Dok B", "451b")

    html = client.get(
        "/radni",
        params={
            "sekcija": "dokumenti",
            "dok_pretraga": "Sort Dok",
            "dok_sort": "kupac",
            "dok_smjer": "desc",
        },
    ).text
    panel = html[html.index('id="rad-dokumenti"'):html.index('id="rad-jn"')]
    tablica = panel.split("<tbody>", 1)[1]
    assert tablica.index("Sort Dok B") < tablica.index("Sort Dok A")


def test_jn_tab_sortira_po_datumu_otvaranja(client: TestClient) -> None:
    kupac = _novi_kupac("Sort JN", "452")
    _novi_jn(client, kupac, "JN-SORT-STARI", datum_otvaranja="2026-01-01")
    _novi_jn(client, kupac, "JN-SORT-NOVI", datum_otvaranja="2026-11-27")

    html = client.get(
        "/radni",
        params={"sekcija": "jn", "jn_sort": "datum", "jn_smjer": "asc"},
    ).text
    panel = html[html.index('id="rad-jn"'):html.index('id="rad-dispozicije"')]
    tablica = panel.split("<tbody>", 1)[1]
    assert tablica.index("JN-SORT-STARI") < tablica.index("JN-SORT-NOVI")


def test_jn_dispozicije_sortiranje_radi_i_za_sumariju(client: TestClient) -> None:
    kupac = _novi_kupac("Sort JD", "453")
    jn_id = _novi_jn(client, kupac, "JN 26-SORT", sumarija_kod="JA")
    _nova_jn_dispozicija(client, jn_id, "JD-SORT-MALA", 3)
    _nova_jn_dispozicija(client, jn_id, "JD-SORT-VELIKA", 9)
    parametri = {
        "sekcija": "javno_nadmetanje",
        "jnk_sort": "kolicina",
        "jnk_smjer": "desc",
    }

    html = client.get("/radni", params=parametri).text
    panel = html[html.index('id="rad-javno_nadmetanje"'):html.index('id="rad-jn_popratnice"')]
    tablica = panel.split("<tbody>", 1)[1]
    assert tablica.index("JD-SORT-VELIKA") < tablica.index("JD-SORT-MALA")

    _prijavi(client, "JA")
    html = client.get("/radni", params=parametri).text
    panel = html[html.index('id="rad-javno_nadmetanje"'):]
    assert "jnk_sort=kolicina" in panel
    tablica = panel.split("<tbody>", 1)[1]
    assert tablica.index("JD-SORT-VELIKA") < tablica.index("JD-SORT-MALA")


def test_popratnica_dobiva_automatski_broj_po_sumariji_i_datumu(
    client: TestClient,
) -> None:
    kupac_id = _novi_kupac("Auto popratnica", "470")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    dispozicije = [
        _nova_dispozicija(client, kupac_id, f"D-AUTO-{i}", 10, ugovor_id)
        for i in range(1, 4)
    ]

    for dispozicija_id, datum in zip(
        dispozicije, ("2026-01-16", "2026-01-16", "2026-01-17")
    ):
        podaci = _otprema_podaci("", dispozicija_id, 1)
        podaci["datum"] = datum
        odgovor = client.post(
            "/radni/otpreme/novo", data=podaci, follow_redirects=False
        )
        assert odgovor.status_code == 303, odgovor.text

    brojevi = [
        red["broj_popratnice"]
        for red in db.fetch_all(
            "SELECT broj_popratnice FROM otprema ORDER BY id"
        )
    ]
    assert brojevi == ["1/16012026", "2/16012026", "1/17012026"]


def test_popratnica_odbija_duplikat_u_istoj_sumariji(client: TestClient) -> None:
    kupac_id = _novi_kupac("Duplikat popratnica", "471")
    ugovor_id = _novi_ugovor(client, kupac_id, 100)
    prva = _nova_dispozicija(client, kupac_id, "D-DUP-1", 10, ugovor_id)
    druga = _nova_dispozicija(client, kupac_id, "D-DUP-2", 10, ugovor_id)

    assert client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci("P-RUCNA", prva, 1),
        follow_redirects=False,
    ).status_code == 303
    odgovor = client.post(
        "/radni/otpreme/novo",
        data=_otprema_podaci(" p-rucna ", druga, 1),
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "postoji u ovoj" in odgovor.text
    assert 'value=" p-rucna "' in odgovor.text


def test_greska_na_novom_ugovoru_zadrzava_unos_i_otvara_formu(
    client: TestClient,
) -> None:
    kupac_id = _novi_kupac("Retention ugovor", "472")
    podaci = _ugovor_podaci(kupac_id)
    podaci["godina"] = "1999"
    podaci["napomena"] = "zadrzi ovaj unos"

    odgovor = client.post(
        "/radni/ugovori/novo", data=podaci, follow_redirects=False
    )
    assert odgovor.status_code == 400
    assert 'value="1999"' in odgovor.text
    assert 'value="zadrzi ovaj unos"' in odgovor.text
    indeks = odgovor.text.index('id="obrazak-ugovori-novi"')
    assert "hidden" not in odgovor.text[indeks - 80:indeks]


def test_novi_kupac_i_izjava_stvaraju_ugovor_s_nultom_osnovicom(
    client: TestClient,
) -> None:
    podaci = {
        "naziv": "Novi Kupac Izjava",
        "oib": "473",
        "kupac_napomena": "Prijenos ugovora",
        "godina": "2026",
        "vrsta_id": str(_id("vrsta:BUKVA")),
        "klasa_id": str(_id("klasa:I-III")),
        "tip": "TR",
        "iznos": "50",
        "datum": "2026-01-20",
        "napomena": "Pocetni prijenos",
    }
    odgovor = client.post(
        "/radni/ugovori/novi-kupac-izjava",
        data=podaci,
        follow_redirects=False,
    )
    assert odgovor.status_code == 303, odgovor.text

    kupac = db.fetch_one("SELECT id, napomena FROM kupac WHERE oib = ?", ("473",))
    assert kupac is not None
    ugovor = db.fetch_one(
        "SELECT id, kolicina_ugovorena FROM ugovor WHERE kupac_id = ?",
        (kupac["id"],),
    )
    assert ugovor is not None
    assert ugovor["kolicina_ugovorena"] == 0
    izjava = db.fetch_one(
        "SELECT iznos, napomena FROM izjava WHERE ugovor_id = ?", (ugovor["id"],)
    )
    assert izjava == {"iznos": 50.0, "napomena": "Pocetni prijenos"}

    _nova_dispozicija(
        client, int(kupac["id"]), "D-NOVI-KUPAC", 10, int(ugovor["id"])
    )
    html = client.get(
        "/radni", params={"sekcija": "ugovori", "uredi": ugovor["id"]}
    ).text
    assert "Novi Kupac Izjava" in html
    assert "Pocetni prijenos" in html


def test_novi_kupac_i_izjava_odbija_postojeci_oib(client: TestClient) -> None:
    kupac_id = _novi_kupac("Postojeci OIB", "474")
    podaci = {
        "naziv": "Duplikat OIB",
        "oib": "474",
        "godina": "2026",
        "vrsta_id": str(_id("vrsta:BUKVA")),
        "klasa_id": str(_id("klasa:I-III")),
        "tip": "TR",
        "iznos": "10",
        "datum": "2026-01-20",
    }
    odgovor = client.post(
        "/radni/ugovori/novi-kupac-izjava",
        data=podaci,
        follow_redirects=False,
    )
    assert odgovor.status_code == 400
    assert "OIB" in odgovor.text
    assert 'value="Duplikat OIB"' in odgovor.text
    assert db.fetch_one("SELECT COUNT(*) AS broj FROM kupac WHERE id = ?", (kupac_id,))[
        "broj"
    ] == 1
