PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sumarija (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kod TEXT NOT NULL CHECK (length(trim(kod)) > 0),
    naziv TEXT NOT NULL CHECK (length(trim(naziv)) > 0),
    aktivan INTEGER NOT NULL DEFAULT 1 CHECK (aktivan IN (0, 1)),
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_sumarija_kod ON sumarija(upper(trim(kod)));

CREATE TABLE IF NOT EXISTS vrsta (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kod TEXT NOT NULL CHECK (length(trim(kod)) > 0),
    naziv TEXT NOT NULL CHECK (length(trim(naziv)) > 0),
    aktivan INTEGER NOT NULL DEFAULT 1 CHECK (aktivan IN (0, 1)),
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_vrsta_kod ON vrsta(upper(trim(kod)));

CREATE TABLE IF NOT EXISTS klasa (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kod TEXT NOT NULL CHECK (length(trim(kod)) > 0),
    naziv TEXT NOT NULL CHECK (length(trim(naziv)) > 0),
    aktivan INTEGER NOT NULL DEFAULT 1 CHECK (aktivan IN (0, 1)),
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_klasa_kod ON klasa(upper(trim(kod)));

CREATE TABLE IF NOT EXISTS vrsta_klasa (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vrsta_id INTEGER NOT NULL REFERENCES vrsta(id),
    klasa_id INTEGER NOT NULL REFERENCES klasa(id),
    tip TEXT NOT NULL CHECK (tip IN ('TR', 'PR')),
    aktivan INTEGER NOT NULL DEFAULT 1 CHECK (aktivan IN (0, 1)),
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_vrsta_klasa_kombinacija
    ON vrsta_klasa(vrsta_id, klasa_id, tip);

CREATE TABLE IF NOT EXISTS kupac (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    naziv TEXT NOT NULL CHECK (length(trim(naziv)) > 0),
    oib TEXT CHECK (oib IS NULL OR length(trim(oib)) > 0),
    napomena TEXT,
    blokiran INTEGER NOT NULL DEFAULT 0 CHECK (blokiran IN (0, 1)),
    blokada_razlog TEXT,
    blokada_od TEXT CHECK (
        blokada_od IS NULL OR (
            length(blokada_od) = 10
            AND blokada_od GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
            AND date(blokada_od) = blokada_od
        )
    ),
    blokada_do TEXT CHECK (
        blokada_do IS NULL OR (
            length(blokada_do) = 10
            AND blokada_do GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
            AND date(blokada_do) = blokada_do
        )
    ),
    blokada_user_id INTEGER REFERENCES korisnik(id),
    blokada_at TEXT,
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0),
    CHECK (
        (blokiran = 0 AND blokada_razlog IS NULL AND blokada_od IS NULL AND blokada_do IS NULL)
        OR (
            blokiran = 1
            AND blokada_od IS NOT NULL
            AND (blokada_do IS NULL OR blokada_do >= blokada_od)
        )
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_kupac_oib ON kupac(upper(trim(oib)));

CREATE TABLE IF NOT EXISTS korisnik (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ime TEXT NOT NULL CHECK (length(trim(ime)) > 0),
    uloga TEXT NOT NULL CHECK (uloga IN ('komercijala', 'voditelj', 'sumarija', 'admin')),
    sumarija_id INTEGER REFERENCES sumarija(id),
    aktivan INTEGER NOT NULL DEFAULT 1 CHECK (aktivan IN (0, 1)),
    kod TEXT,
    pin_hash TEXT,
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0),
    CHECK (
        (uloga = 'sumarija' AND sumarija_id IS NOT NULL)
        OR (uloga IN ('komercijala', 'voditelj', 'admin') AND sumarija_id IS NULL)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_korisnik_kod ON korisnik(upper(trim(kod)));

CREATE TABLE IF NOT EXISTS prijava_pokusaj (
    korisnik_id INTEGER PRIMARY KEY REFERENCES korisnik(id) ON DELETE CASCADE,
    neuspjeli INTEGER NOT NULL DEFAULT 0 CHECK (neuspjeli >= 0),
    zakljucan_do INTEGER,
    zadnji_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ugovor (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    godina INTEGER NOT NULL CHECK (godina BETWEEN 2000 AND 2100),
    kupac_id INTEGER NOT NULL REFERENCES kupac(id),
    vrsta_id INTEGER NOT NULL,
    klasa_id INTEGER NOT NULL,
    tip TEXT NOT NULL CHECK (tip IN ('TR', 'PR')),
    kolicina_ugovorena REAL NOT NULL CHECK (kolicina_ugovorena >= 0 AND kolicina_ugovorena < 1e308),
    napomena TEXT,
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0),
    FOREIGN KEY (vrsta_id, klasa_id, tip)
        REFERENCES vrsta_klasa(vrsta_id, klasa_id, tip)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_ugovor_kljuc
    ON ugovor(godina, kupac_id, vrsta_id, klasa_id, tip);
CREATE INDEX IF NOT EXISTS ix_ugovor_kupac ON ugovor(kupac_id);

CREATE TABLE IF NOT EXISTS izjava (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ugovor_id INTEGER NOT NULL REFERENCES ugovor(id) ON DELETE CASCADE,
    iznos REAL NOT NULL CHECK (iznos != 0 AND abs(iznos) < 1e308),
    datum TEXT NOT NULL CHECK (
        length(datum) = 10
        AND datum GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(datum) = datum
    ),
    napomena TEXT,
    created_by INTEGER REFERENCES korisnik(id),
    created_at TEXT,
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE INDEX IF NOT EXISTS ix_izjava_ugovor ON izjava(ugovor_id);

CREATE TABLE IF NOT EXISTS dokument (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ugovor_id INTEGER NOT NULL REFERENCES ugovor(id) ON DELETE CASCADE,
    naziv TEXT NOT NULL CHECK (length(trim(naziv)) > 0),
    putanja TEXT NOT NULL CHECK (length(trim(putanja)) > 0),
    velicina INTEGER NOT NULL CHECK (velicina >= 0),
    upload_at TEXT NOT NULL,
    korisnik_id INTEGER REFERENCES korisnik(id),
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE INDEX IF NOT EXISTS ix_dokument_ugovor ON dokument(ugovor_id, id);

CREATE TABLE IF NOT EXISTS jn (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    broj TEXT NOT NULL CHECK (length(trim(broj)) > 0),
    kupac_id INTEGER NOT NULL REFERENCES kupac(id),
    sumarija_id INTEGER NOT NULL REFERENCES sumarija(id),
    datum_otvaranja TEXT NOT NULL CHECK (
        length(datum_otvaranja) = 10
        AND datum_otvaranja GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(datum_otvaranja) = datum_otvaranja
    ),
    placeno TEXT NOT NULL CHECK (placeno IN ('DA', 'NE', 'GARANCIJA')),
    napomena TEXT,
    created_by INTEGER REFERENCES korisnik(id),
    created_at TEXT,
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_jn_kljuc
    ON jn(upper(trim(broj)), kupac_id, sumarija_id);
CREATE INDEX IF NOT EXISTS ix_jn_sumarija ON jn(sumarija_id, datum_otvaranja);

CREATE TABLE IF NOT EXISTS dispozicija (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    broj TEXT NOT NULL CHECK (length(trim(broj)) > 0),
    godina INTEGER NOT NULL CHECK (godina BETWEEN 2000 AND 2100),
    sumarija_id INTEGER NOT NULL REFERENCES sumarija(id),
    kupac_id INTEGER NOT NULL REFERENCES kupac(id),
    ugovor_id INTEGER REFERENCES ugovor(id),
    vrsta_id INTEGER NOT NULL,
    klasa_id INTEGER NOT NULL,
    tip TEXT NOT NULL CHECK (tip IN ('TR', 'PR')),
    kolicina REAL NOT NULL CHECK (kolicina > 0 AND kolicina < 1e308),
    datum_izdavanja TEXT NOT NULL CHECK (
        length(datum_izdavanja) = 10
        AND datum_izdavanja GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(datum_izdavanja) = datum_izdavanja
    ),
    jn_id INTEGER REFERENCES jn(id) ON DELETE CASCADE,
    javna_nabava INTEGER NOT NULL DEFAULT 0 CHECK (javna_nabava IN (0, 1)),
    napomena TEXT,
    status TEXT NOT NULL DEFAULT 'otvorena' CHECK (status IN ('otvorena', 'zatvorena')),
    created_by INTEGER REFERENCES korisnik(id),
    created_at TEXT,
    closed_at TEXT,
    kolicina_eff REAL CHECK (kolicina_eff IS NULL OR (kolicina_eff >= 0 AND kolicina_eff < 1e308)),
    povratak_ugovoru REAL CHECK (povratak_ugovoru IS NULL OR (povratak_ugovoru >= 0 AND povratak_ugovoru < 1e308)),
    zatvorena_po INTEGER REFERENCES korisnik(id),
    zatvorena_napomena TEXT,
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_dispozicija_broj ON dispozicija(upper(trim(broj)));
CREATE INDEX IF NOT EXISTS ix_dispozicija_sumarija
    ON dispozicija(sumarija_id, status);
CREATE INDEX IF NOT EXISTS ix_dispozicija_ugovor ON dispozicija(ugovor_id);

CREATE TABLE IF NOT EXISTS otprema (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    broj_popratnice TEXT NOT NULL CHECK (length(trim(broj_popratnice)) > 0),
    sumarija_id INTEGER NOT NULL REFERENCES sumarija(id),
    dispozicija_id INTEGER NOT NULL REFERENCES dispozicija(id),
    datum TEXT NOT NULL CHECK (
        length(datum) = 10
        AND datum GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(datum) = datum
    ),
    kolicina REAL NOT NULL CHECK (kolicina > 0 AND kolicina < 1e308),
    napomena TEXT,
    created_by INTEGER REFERENCES korisnik(id),
    created_at TEXT,
    ponistena INTEGER NOT NULL DEFAULT 0 CHECK (ponistena IN (0, 1)),
    ponistena_razlog TEXT,
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_otprema_broj_popratnice
    ON otprema(sumarija_id, upper(trim(broj_popratnice)));
CREATE INDEX IF NOT EXISTS ix_otprema_sumarija ON otprema(sumarija_id, datum);
CREATE INDEX IF NOT EXISTS ix_otprema_dispozicija ON otprema(dispozicija_id);
CREATE INDEX IF NOT EXISTS ix_otprema_datum ON otprema(datum);

CREATE TABLE IF NOT EXISTS stop_potvrda (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kupac_id INTEGER NOT NULL REFERENCES kupac(id),
    korisnik_id INTEGER NOT NULL REFERENCES korisnik(id),
    datum TEXT NOT NULL CHECK (
        length(datum) = 10
        AND datum GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(datum) = datum
    ),
    napomena TEXT,
    seed_key TEXT UNIQUE CHECK (seed_key IS NULL OR length(trim(seed_key)) > 0)
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entitet TEXT NOT NULL CHECK (length(trim(entitet)) > 0),
    entitet_id INTEGER NOT NULL,
    radnja TEXT NOT NULL CHECK (length(trim(radnja)) > 0),
    opis TEXT,
    korisnik_id INTEGER REFERENCES korisnik(id),
    datum TEXT NOT NULL CHECK (
        length(datum) = 10
        AND datum GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(datum) = datum
    )
);

CREATE INDEX IF NOT EXISTS ix_audit_datum ON audit(datum, id);
CREATE INDEX IF NOT EXISTS ix_audit_entitet ON audit(entitet, entitet_id);

CREATE TABLE IF NOT EXISTS uvoz_csv (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    datoteka TEXT NOT NULL CHECK (length(trim(datoteka)) > 0),
    status TEXT NOT NULL CHECK (status IN ('pripremljen', 'uvažen', 'odbijen')),
    poruka TEXT,
    datum TEXT NOT NULL CHECK (
        length(datum) = 10
        AND datum GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(datum) = datum
    )
);
