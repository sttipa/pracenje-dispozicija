from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from fastapi import HTTPException

from . import db

MAX_DOKUMENT_BAJTOVA = 20 * 1024 * 1024


def uploads_root() -> Path:
    putanja = os.environ.get("DISPOZICIJE_UPLOADS")
    return Path(putanja) if putanja else db.ROOT / "instance" / "uploads"


def sigurno_ime_dokumenta(naziv: str) -> str:
    osnovno = Path(naziv or "dokument.pdf").name
    osnovno = unicodedata.normalize("NFKD", osnovno)
    osnovno = "".join(znak for znak in osnovno if not unicodedata.combining(znak))
    osnovno = re.sub(r"[^A-Za-z0-9._-]+", "_", osnovno).strip("._")
    if not osnovno or not osnovno.lower().endswith(".pdf"):
        osnovno = (osnovno or "dokument") + ".pdf"
    return osnovno[:120]


def putanja_dokumenta(relativna_putanja: str) -> Path:
    korijen = uploads_root().resolve()
    cilj = (korijen / relativna_putanja).resolve()
    if korijen != cilj and korijen not in cilj.parents:
        raise HTTPException(404, "Dokument ne postoji.")
    return cilj
