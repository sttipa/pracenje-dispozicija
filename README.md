# Praćenje dispozicija

Aplikacija za vođenje dispozicija, ugovora, javnih nadmetanja, otprema i povezanih dokumenata.

## Struktura

- `app/` — FastAPI aplikacija, predlošci i statički resursi
- `tests/` — pytest testovi
- `instance/` — lokalna baza i PDF dokumenti (nisu u Gitu)
- `.env.example` — primjer konfiguracije

## Pokretanje

```powershell
cd C:\VSCode\pracenje-dispozicija
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:DISPOZICIJE_TAJNA="promijeni-ovu-tajnu"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Aplikacija: http://127.0.0.1:8000  
Zdravlje: http://127.0.0.1:8000/health

## Testovi

```powershell
pytest -q
```

Testovi koriste privremenu bazu i ne diraju podatke u `instance/`.
