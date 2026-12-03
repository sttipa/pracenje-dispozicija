from __future__ import annotations

import threading
import time

_pocetak = time.monotonic()
_zakljucano = threading.Lock()
_ukupno = 0
_po_statusu: dict[str, int] = {}
_trajanje = 0.0


def zabiljezi(status: int, trajanje_s: float) -> None:
    global _ukupno, _trajanje
    razred = f"{status // 100}xx"
    with _zakljucano:
        _ukupno += 1
        _trajanje += trajanje_s
        _po_statusu[razred] = _po_statusu.get(razred, 0) + 1


def snimka() -> dict[str, object]:
    with _zakljucano:
        return {
            "ukupno": _ukupno,
            "po_statusu": dict(_po_statusu),
            "trajanje": _trajanje,
            "uptime": time.monotonic() - _pocetak,
        }


def prometheus() -> str:
    podaci = snimka()
    linije = [
        "# HELP dispozicije_requests_total Ukupan broj HTTP zahtjeva.",
        "# TYPE dispozicije_requests_total counter",
        f"dispozicije_requests_total {podaci['ukupno']}",
        "# HELP dispozicije_responses_total Broj odgovora po statusnom razredu.",
        "# TYPE dispozicije_responses_total counter",
    ]
    for razred, broj in sorted(podaci["po_statusu"].items()):  # type: ignore[union-attr]
        linije.append(f'dispozicije_responses_total{{status="{razred}"}} {broj}')
    linije.extend(
        [
            "# HELP dispozicije_request_seconds_sum Ukupno trajanje zahtjeva u sekundama.",
            "# TYPE dispozicije_request_seconds_sum counter",
            f"dispozicije_request_seconds_sum {podaci['trajanje']:.6f}",
            "# HELP dispozicije_uptime_seconds Vrijeme rada procesa u sekundama.",
            "# TYPE dispozicije_uptime_seconds gauge",
            f"dispozicije_uptime_seconds {podaci['uptime']:.3f}",
        ]
    )
    return "\n".join(linije) + "\n"
