from __future__ import annotations

from datetime import date
from typing import Any

from .validacija import tekst

TIP_OPCIJE = (
    {"value": "TR", "label": "TR — trupci"},
    {"value": "PR", "label": "PR — prostorno drvo"},
)
STATUS_OPCIJE = (
    {"value": "otvorena", "label": "otvorena"},
    {"value": "zatvorena", "label": "zatvorena"},
)
PLACENO_OPCIJE = (
    {"value": "DA", "label": "DA"},
    {"value": "NE", "label": "NE"},
    {"value": "GARANCIJA", "label": "GARANCIJA"},
)
JN_ROK_DANA = 15

SVE_OTPREME = {"admin", "komercijala", "voditelj"}
OTPREMNI_ZAPISI = {"otpreme", "jn_popratnice"}

IZVORI = {
    "kupac": ("kupac", "1 = 1", "naziv, oib"),
    "sumarija": ("sumarija", "aktivan = 1", "kod, naziv"),
    "vrsta": ("vrsta", "aktivan = 1", "kod, naziv"),
    "klasa": ("klasa", "aktivan = 1", "kod, naziv"),
    "korisnik": ("korisnik", "aktivan = 1", "ime"),
    "jn": ("jn", "1 = 1", "broj, datum_otvaranja"),
}

IZJAVE_SUM = "COALESCE((SELECT SUM(i.iznos) FROM izjava i WHERE i.ugovor_id = u.id), 0)"
KOLICINA_D = "COALESCE(d.kolicina_eff, d.kolicina)"
PREOSTALO_D = f"""({KOLICINA_D} - COALESCE((
    SELECT SUM(o.kolicina) FROM otprema o
    WHERE o.dispozicija_id = d.id AND o.ponistena = 0
), 0))"""
ODABIR_D = f"""
    SELECT d.id, d.broj, d.godina, d.kolicina, d.kolicina_eff,
           d.datum_izdavanja, d.status, d.javna_nabava,
           d.povratak_ugovoru, d.zatvorena_napomena,
           d.napomena, s.naziv AS sumarija, k.naziv AS kupac,
           k.blokiran AS kupac_blokiran,
           v.kod AS vrsta, kl.kod AS klasa, d.tip,
           {PREOSTALO_D} AS preostalo
    FROM dispozicija d
    JOIN sumarija s ON s.id = d.sumarija_id
    JOIN kupac k ON k.id = d.kupac_id
    JOIN vrsta v ON v.id = d.vrsta_id
    JOIN klasa kl ON kl.id = d.klasa_id
"""
BROJ_D = """
    SELECT COUNT(*) FROM dispozicija d
    JOIN sumarija s ON s.id = d.sumarija_id
    JOIN kupac k ON k.id = d.kupac_id
    JOIN vrsta v ON v.id = d.vrsta_id
    JOIN klasa kl ON kl.id = d.klasa_id
"""
ODABIR_O = """
    SELECT o.id, o.broj_popratnice, o.datum, o.kolicina, o.ponistena,
           o.ponistena_razlog, d.broj AS dispozicija, k.naziv AS kupac,
           s.naziv AS sumarija, v.kod AS vrsta, kl.kod AS klasa, d.tip
    FROM otprema o
    JOIN dispozicija d ON d.id = o.dispozicija_id
    JOIN sumarija s ON s.id = d.sumarija_id
    JOIN kupac k ON k.id = d.kupac_id
    JOIN vrsta v ON v.id = d.vrsta_id
    JOIN klasa kl ON kl.id = d.klasa_id
"""
BROJ_O = """
    SELECT COUNT(*) FROM otprema o
    JOIN dispozicija d ON d.id = o.dispozicija_id
    JOIN sumarija s ON s.id = d.sumarija_id
    JOIN kupac k ON k.id = d.kupac_id
    JOIN vrsta v ON v.id = d.vrsta_id
    JOIN klasa kl ON kl.id = d.klasa_id
"""

SORT_OPCIJE = {
    "ugovori": {
        "id": "u.id",
        "godina": "u.godina",
        "kupac": "k.naziv",
        "vrsta": "v.kod",
        "klasa": "kl.kod",
        "ugovoreno": "u.kolicina_ugovorena",
        "ugovor_plus_izjave": f"u.kolicina_ugovorena + {IZJAVE_SUM}",
        "napisano_dispozicija": f"""COALESCE((
            SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
        ), 0)""",
        "izdano": f"""COALESCE((
            SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id
        ), 0)""",
        "za_napisati_disp": f"u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE(("
        f"SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id), 0)",
        "preostalo": f"u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE(("
        f"SELECT SUM({KOLICINA_D}) FROM dispozicija d WHERE d.ugovor_id = u.id), 0)",
        "za_otpremiti": f"u.kolicina_ugovorena + {IZJAVE_SUM} - COALESCE(("
        "SELECT SUM(o.kolicina) FROM otprema o JOIN dispozicija d2 ON d2.id = o.dispozicija_id WHERE d2.kupac_id = u.kupac_id AND d2.javna_nabava = 0 AND o.ponistena = 0), 0)",
        "preostalo_postotak": "preostalo_postotak",
    },
    "dispozicije": {
        "broj": "d.broj",
        "datum": "d.datum_izdavanja",
        "sumarija": "s.naziv",
        "kupac": "k.naziv",
        "vrsta": "v.kod || '-' || kl.kod || '-' || d.tip",
        "kolicina": "d.kolicina",
        "preostalo": PREOSTALO_D,
        "status": "d.status",
    },
    "otpreme": {
        "broj": "o.broj_popratnice",
        "datum": "o.datum",
        "dispozicija": "d.broj",
        "sumarija": "s.naziv",
        "kupac": "k.naziv",
        "vrsta": "v.kod || '-' || kl.kod || '-' || d.tip",
        "kolicina": "o.kolicina",
        "ponistena": "o.ponistena",
    },
    "blokade": {
        "kupac": "k.naziv",
        "oib": "k.oib",
        "razlog": "k.blokada_razlog",
        "od": "k.blokada_od",
        "do": "k.blokada_do",
    },
    "dokumenti": {
        "kupac": "k.naziv",
        "oib": "COALESCE(k.oib, '')",
        "ugovori": "(SELECT COUNT(*) FROM ugovor u WHERE u.kupac_id = k.id)",
        "pdf": "(SELECT COUNT(*) FROM dokument d JOIN ugovor u2 ON u2.id = d.ugovor_id WHERE u2.kupac_id = k.id)",
    },
    "jn": {
        "kupac": "k.naziv",
        "broj": "j.broj",
        "datum": "j.datum_otvaranja",
        "placeno": "j.placeno",
        "sumarija": "s.naziv",
        "broj_disp": "GROUP_CONCAT(DISTINCT d.broj)",
        "kolicina": "COALESCE(SUM(d.kolicina), 0)",
        "otprema": "COALESCE(SUM(otp.otpremljeno), 0)",
        "preostalo": "COALESCE(SUM(d.kolicina), 0) - COALESCE(SUM(otp.otpremljeno), 0)",
    },
    "javno_nadmetanje": {
        "jn": "j.broj",
        "broj": "d.broj",
        "kupac": "k.naziv",
        "sumarija": "s.naziv",
        "vrsta": "v.kod || '-' || kl.kod || '-' || d.tip",
        "kolicina": "d.kolicina",
        "otpremljeno": """COALESCE((
            SELECT SUM(o.kolicina) FROM otprema o
            WHERE o.dispozicija_id = d.id AND o.ponistena = 0
        ), 0)""",
        "preostalo": PREOSTALO_D,
        "status": "d.status",
    },
}

SORT_SUMARIJA = {
    "dispozicije": {"broj", "kupac", "vrsta", "kolicina", "preostalo"},
    "otpreme": {"broj", "kupac", "vrsta", "kolicina"},
    "javno_nadmetanje": {
        "jn",
        "broj",
        "kupac",
        "vrsta",
        "kolicina",
        "otpremljeno",
        "preostalo",
        "status",
    },
}
SORT_ZADANO = {
    "ugovori": "u.godina DESC, k.naziv, v.kod, kl.kod",
    "dispozicije": "d.datum_izdavanja DESC, d.broj",
    "otpreme": "o.datum DESC, o.broj_popratnice",
    "blokade": "k.naziv",
    "dokumenti": "k.naziv, k.id",
    "jn": "j.datum_otvaranja DESC, j.id DESC",
    "javno_nadmetanje": "j.datum_otvaranja DESC, d.id DESC",
}
SORT_TIE = {
    "ugovori": "u.id DESC",
    "dispozicije": "d.id DESC",
    "otpreme": "o.id DESC",
    "blokade": "k.id DESC",
    "dokumenti": "k.id DESC",
    "jn": "j.id DESC",
    "javno_nadmetanje": "d.id DESC",
}
SORT_OPCIJE["jn_popratnice"] = SORT_OPCIJE["otpreme"]
SORT_SUMARIJA["jn_popratnice"] = SORT_SUMARIJA["otpreme"]
SORT_ZADANO["jn_popratnice"] = SORT_ZADANO["otpreme"]
SORT_TIE["jn_popratnice"] = SORT_TIE["otpreme"]


def polje(
    ime: str,
    natpis: str,
    tip: str = "text",
    obavezan: bool = True,
    izvornik: str | None = None,
    fiksne: tuple[dict[str, str], ...] | None = None,
    zadano: Any = None,
    cijeli: bool = False,
) -> dict[str, Any]:
    return {
        "ime": ime,
        "natpis": natpis,
        "tip": tip,
        "obavezan": obavezan,
        "izvornik": izvornik,
        "fiksne": fiksne,
        "zadano": zadano,
        "cijeli": cijeli,
    }


def _polja_otpreme(izvornik: str = "dispozicija") -> list[dict[str, Any]]:
    return [
        polje("broj_popratnice", "Broj popratnice (prazno = automatski)", obavezan=False),
        polje("dispozicija_id", "JN dispozicija" if izvornik == "jn_dispozicija" else "Dispozicija", "dispozicija", izvornik=izvornik),
        polje("datum", "Datum otpreme", "date", zadano=date.today().isoformat()),
        polje("kolicina", "Količina (m³)", "number"),
        polje("napomena", "Napomena", obavezan=False),
        polje("ponistena", "Poništena", "checkbox", False, zadano=0),
        polje("ponistena_razlog", "Razlog poništenja", obavezan=False),
    ]


KONFIG: dict[str, dict[str, Any]] = {
    "ugovori": {
        "naziv": "Ugovori",
        "tablica": "ugovor",
        "polja": [
            polje("godina", "Godina", "number", cijeli=True, zadano=date.today().year),
            polje("kupac_id", "Kupac", "select", izvornik="kupac"),
            polje("vrsta_id", "Vrsta drveta", "select", izvornik="vrsta"),
            polje("klasa_id", "Klasa drveta", "select", izvornik="klasa"),
            polje("tip", "Tip", "select", fiksne=TIP_OPCIJE, zadano="TR"),
            polje("kolicina_ugovorena", "Ugovorena količina (m³)", "number"),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
    "dispozicije": {
        "naziv": "Dispozicije",
        "tablica": "dispozicija",
        "polja": [
            polje("broj", "Broj dispozicije"),
            polje("godina", "Godina", "number", cijeli=True, zadano=date.today().year),
            polje("sumarija_id", "Šumarija", "select", izvornik="sumarija"),
            polje("kupac_id", "Kupac", "select", izvornik="kupac"),
            polje("ugovor_id", "Ugovor", "select", False, izvornik="ugovor"),
            polje("vrsta_id", "Vrsta drveta", "select", izvornik="vrsta"),
            polje("klasa_id", "Klasa drveta", "select", izvornik="klasa"),
            polje("tip", "Tip", "select", fiksne=TIP_OPCIJE, zadano="TR"),
            polje("kolicina", "Količina (m³)", "number"),
            polje("datum_izdavanja", "Datum izdavanja", "date", zadano=date.today().isoformat()),
            polje("status", "Status", "select", fiksne=STATUS_OPCIJE, zadano="otvorena"),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
    "otpreme": {
        "naziv": "Otpreme",
        "tablica": "otprema",
        "polja": _polja_otpreme(),
    },
    "jn_popratnice": {
        "naziv": "JN_popratnice",
        "tablica": "otprema",
        "polja": _polja_otpreme("jn_dispozicija"),
    },
    "blokade": {
        "naziv": "Blokade kupaca",
        "tablica": "stop_potvrda",
        "polja": [
            polje("kupac_id", "Kupac", "select", izvornik="kupac"),
            polje("korisnik_id", "Korisnik koji potvrđuje STOP", "select", izvornik="korisnik"),
            polje("datum", "Datum potvrde", "date", zadano=date.today().isoformat()),
            polje("blokada_razlog", "Razlog blokade (opcionalno)", obavezan=False),
            polje("blokada_od", "Blokada od", "date"),
            polje("blokada_do", "Blokada do (opcionalno)", "date", obavezan=False),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
    "jn": {
        "naziv": "JN_STANJE",
        "tablica": "jn",
        "polja": [
            polje("broj", "Broj JN"),
            polje("kupac_id", "Kupac — odaberi ili upiši novi", "kupac", izvornik="kupac"),
            polje("sumarija_id", "Šumarija", "select", izvornik="sumarija"),
            polje("datum_otvaranja", "Datum otvaranja JN", "date", zadano=date.today().isoformat()),
            polje("placeno", "Plaćeno", "select", fiksne=PLACENO_OPCIJE, zadano="DA"),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
    "javno_nadmetanje": {
        "naziv": "JN_dispozicije",
        "tablica": "dispozicija",
        "polja": [
            polje("jn_id", "Javno nadmetanje", "select", izvornik="jn"),
            polje("broj", "Broj dispozicije"),
            polje("godina", "Godina", "number", cijeli=True, zadano=date.today().year),
            polje("sumarija_id", "Šumarija", "select", izvornik="sumarija"),
            polje("kupac_id", "Kupac — odaberi ili upiši novi", "kupac", izvornik="kupac"),
            polje("vrsta_id", "Vrsta drveta", "select", izvornik="vrsta"),
            polje("klasa_id", "Klasa drveta", "select", izvornik="klasa"),
            polje("tip", "Tip", "select", fiksne=TIP_OPCIJE, zadano="TR"),
            polje("kolicina", "Količina (m³)", "number"),
            polje("datum_izdavanja", "Datum izdavanja", "date", zadano=date.today().isoformat()),
            polje("status", "Status", "select", fiksne=STATUS_OPCIJE, zadano="otvorena"),
            polje("napomena", "Napomena", obavezan=False),
        ],
    },
}
