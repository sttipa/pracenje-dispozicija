from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from . import auth, db
from .konfiguracija import JN_ROK_DANA

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))


def _scope(korisnik: dict[str, Any]) -> int | None:
    return korisnik.get("sumarija_id") if korisnik["uloga"] == "sumarija" else None


def _filter(scope: int | None, kolona: str = "d.sumarija_id") -> tuple[str, tuple[Any, ...]]:
    if scope is None:
        return "", ()
    return f" AND {kolona} = ?", (scope,)


def _kpi(scope: int | None) -> dict[str, Any]:
    uvjet, parametri = _filter(scope)
    with db.connect() as conn:
        statusi = {
            red["status"]: red["broj"]
            for red in conn.execute(
                f"SELECT status, COUNT(*) AS broj FROM dispozicija d WHERE 1=1{uvjet} GROUP BY status",
                parametri,
            ).fetchall()
        }
        otpremljeno = conn.execute(
            f"""
            SELECT COALESCE(SUM(o.kolicina), 0) AS kolicina, COUNT(*) AS broj
            FROM otprema o JOIN dispozicija d ON d.id = o.dispozicija_id
            WHERE o.ponistena = 0{uvjet}
            """,
            parametri,
        ).fetchone()
        kupci = conn.execute(
            "SELECT COUNT(*) AS ukupno, COALESCE(SUM(blokiran), 0) AS blokirani FROM kupac"
        ).fetchone()
        ugovori = conn.execute("SELECT COUNT(*) AS broj FROM ugovor").fetchone()
        rok = (date.today() - timedelta(days=JN_ROK_DANA)).isoformat()
        jn_rok = conn.execute(
            f"""
            SELECT COUNT(*) AS broj FROM jn j
            WHERE upper(j.placeno) = 'NE' AND j.datum_otvaranja < ?
            {"AND j.sumarija_id = ?" if scope is not None else ""}
            """,
            (rok,) if scope is None else (rok, scope),
        ).fetchone()
        po_sumariji = conn.execute(
            f"""
            SELECT s.naziv, COALESCE(SUM(o.kolicina), 0) AS kolicina, COUNT(*) AS broj
            FROM otprema o
            JOIN dispozicija d ON d.id = o.dispozicija_id
            JOIN sumarija s ON s.id = d.sumarija_id
            WHERE o.ponistena = 0{uvjet}
            GROUP BY s.id, s.naziv
            ORDER BY kolicina DESC, s.naziv
            LIMIT 5
            """,
            parametri,
        ).fetchall()
        zadnje = conn.execute(
            f"""
            SELECT o.datum, o.broj_popratnice, o.kolicina, d.broj AS dispozicija,
                   s.naziv AS sumarija
            FROM otprema o
            JOIN dispozicija d ON d.id = o.dispozicija_id
            JOIN sumarija s ON s.id = d.sumarija_id
            WHERE o.ponistena = 0{uvjet}
            ORDER BY o.datum DESC, o.id DESC
            LIMIT 5
            """,
            parametri,
        ).fetchall()
    return {
        "otvorene": statusi.get("otvorena", 0),
        "zatvorene": statusi.get("zatvorena", 0),
        "otpremljeno": otpremljeno["kolicina"],
        "otpreme": otpremljeno["broj"],
        "kupci": kupci["ukupno"],
        "blokirani": kupci["blokirani"],
        "ugovori": ugovori["broj"],
        "jn_rok": jn_rok["broj"],
        "po_sumariji": [dict(red) for red in po_sumariji],
        "zadnje": [dict(red) for red in zadnje],
    }


@router.get("/dashboard")
def dashboard(request: Request):
    korisnik = auth.trenutni_korisnik(request)
    if korisnik is None:
        return RedirectResponse("/prijava", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "korisnik": korisnik,
            "kpi": _kpi(_scope(korisnik)),
            "jedinica": "m³",
        },
    )
