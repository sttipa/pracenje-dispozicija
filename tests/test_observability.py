from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.logiranje import JsonFormatter
from app.main import app


@pytest.fixture
def env_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    putanja = tmp_path / "dispozicije.db"
    monkeypatch.setenv("DISPOZICIJE_DB", str(putanja))
    return putanja


def test_health_i_request_id(env_db: Path) -> None:
    with TestClient(app) as klijent:
        odgovor = klijent.get("/health")
    assert odgovor.status_code == 200
    assert odgovor.json() == {"status": "ok"}
    assert odgovor.headers["x-request-id"]


def test_metrike_se_biljeze(env_db: Path) -> None:
    with TestClient(app) as klijent:
        klijent.get("/health")
        odgovor = klijent.get("/metrics")
    assert odgovor.status_code == 200
    assert "dispozicije_requests_total" in odgovor.text
    assert 'dispozicije_responses_total{status="2xx"}' in odgovor.text
    assert "dispozicije_uptime_seconds" in odgovor.text


def test_json_formatter_ispisuje_strukturirane_podatke() -> None:
    zapis = logging.LogRecord(
        "dispozicije", logging.INFO, __file__, 1, "http_zahtjev", (), None
    )
    zapis.request_id = "abc123"
    zapis.status = 200
    podaci = json.loads(JsonFormatter().format(zapis))
    assert podaci["logger"] == "dispozicije"
    assert podaci["poruka"] == "http_zahtjev"
    assert podaci["request_id"] == "abc123"
    assert podaci["status"] == 200
