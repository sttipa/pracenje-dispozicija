from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

REZERVIRANA = {
    "args", "asctime", "created", "exc_info", "exc_text", "filename", "funcName",
    "levelname", "levelno", "lineno", "module", "msecs", "message", "msg", "name",
    "pathname", "process", "processName", "relativeCreated", "stack_info",
    "thread", "threadName", "taskName",
}


class JsonFormatter(logging.Formatter):
    """Jedan JSON objekt po zapisu, s dodatnim poljima iz `extra`."""

    def format(self, zapis: logging.LogRecord) -> str:
        podaci = {
            "vrijeme": datetime.fromtimestamp(zapis.created, tz=timezone.utc).isoformat(),
            "razina": zapis.levelname,
            "logger": zapis.name,
            "poruka": zapis.getMessage(),
        }
        for kljuc, vrijednost in zapis.__dict__.items():
            if kljuc not in REZERVIRANA and not kljuc.startswith("_"):
                podaci[kljuc] = vrijednost
        if zapis.exc_info:
            podaci["iznimka"] = self.formatException(zapis.exc_info)
        return json.dumps(podaci, ensure_ascii=False, default=str)


def konfiguriraj_logiranje() -> None:
    korijen = logging.getLogger()
    if getattr(korijen, "_dispozicije_konfigurirano", False):
        return
    razina = os.environ.get("DISPOZICIJE_LOG_RAZINA", "INFO").upper()
    korijen.setLevel(getattr(logging, razina, logging.INFO))
    rukovatelj = logging.StreamHandler()
    if os.environ.get("DISPOZICIJE_LOG_JSON", "1") == "1":
        rukovatelj.setFormatter(JsonFormatter())
    else:
        rukovatelj.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
    korijen.addHandler(rukovatelj)
    korijen._dispozicije_konfigurirano = True  # type: ignore[attr-defined]
