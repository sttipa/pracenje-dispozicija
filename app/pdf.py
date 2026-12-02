from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import reportlab
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

_FONT_DIR = Path(reportlab.__file__).parent / "fonts"
for _ime_fonta, _datoteka_fonta in (("Vera", "Vera.ttf"), ("VeraBold", "VeraBd.ttf")):
    if _ime_fonta not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(_ime_fonta, str(_FONT_DIR / _datoteka_fonta)))


def skrati_za_pdf(tekst: Any, font: str, velicina: float, max_sirina: float) -> str:
    izlaz = "" if tekst is None else str(tekst)
    if pdfmetrics.stringWidth(izlaz, font, velicina) <= max_sirina:
        return izlaz
    while izlaz and pdfmetrics.stringWidth(izlaz + "...", font, velicina) > max_sirina:
        izlaz = izlaz[:-1]
    return izlaz + "..."


def wrap_za_pdf(tekst: Any, font: str, velicina: float, max_sirina: float) -> list[str]:
    rijeci = str(tekst or "-").split()
    if not rijeci:
        return ["-"]
    linije: list[str] = []
    trenutna = ""
    for rijec in rijeci:
        kandidat = f"{trenutna} {rijec}".strip()
        if pdfmetrics.stringWidth(kandidat, font, velicina) <= max_sirina:
            trenutna = kandidat
            continue
        if trenutna:
            linije.append(trenutna)
            trenutna = ""
        while rijec and pdfmetrics.stringWidth(rijec, font, velicina) > max_sirina:
            broj_znakova = len(rijec)
            while (
                broj_znakova > 1
                and pdfmetrics.stringWidth(rijec[:broj_znakova] + "...", font, velicina)
                > max_sirina
            ):
                broj_znakova -= 1
            linije.append(rijec[:broj_znakova])
            rijec = rijec[broj_znakova:]
        trenutna = rijec
    if trenutna:
        linije.append(trenutna)
    return linije or ["-"]


def mjera_za_pdf(vrijednost: Any) -> str:
    try:
        broj = float(vrijednost)
    except (TypeError, ValueError):
        return "-"
    return f"{broj:.2f}".replace(".", ",")


def pdf_dispozicije(
    redovi: list[dict[str, Any]],
    korisnik: dict[str, Any],
    *,
    pokazi_jn: bool = False,
) -> bytes:
    izlaz = BytesIO()
    velicina_stranice = landscape(A4) if pokazi_jn else A4
    pdf = canvas.Canvas(izlaz, pagesize=velicina_stranice, pageCompression=0)
    sirina_stranice, visina_stranice = velicina_stranice
    margina = 36
    y = visina_stranice - margina
    font = "Vera"
    velicina = 9
    visina_zaglavlja = 20
    razmak_linija = 11
    if pokazi_jn:
        stupci = [
            ("JN", 90, "left"),
            ("Broj dispozicije", 85, "left"),
            ("Kupac", 170, "left"),
            ("Vrsta/klasa", 130, "left"),
            ("Količina", 55, "right"),
            ("Preostalo", 55, "right"),
            ("Napomena", 184, "left"),
        ]
        sirina_jn = 90
        sirina_broja = 85
        sirina_kupca_stupac = 170
        sirina_vrste_stupac = 130
        sirina_kupca_tekst = 165
        sirina_vrste_tekst = 125
        sirina_kolicine = 55
        sirina_preostalog = 55
        sirina_napomene_stupac = 184
        sirina_napomene_tekst = 179
        naslov = "Ispis JN dispozicija"
        prazna_poruka = "Nema JN dispozicija za odabrane filtere."
    else:
        stupci = [
            ("Broj dispozicije", 86, "left"),
            ("Kupac", 175, "left"),
            ("Vrsta/klasa", 145, "left"),
            ("Količina", 55, "right"),
            ("Preostalo", 62, "right"),
        ]
        sirina_jn = 0
        sirina_broja = 86
        sirina_kupca_stupac = 175
        sirina_vrste_stupac = 145
        sirina_kupca_tekst = 165
        sirina_vrste_tekst = 135
        sirina_kolicine = 55
        sirina_preostalog = 62
        naslov = "Ispis dispozicija"
        prazna_poruka = "Nema dispozicija za odabrane filtere."
    ukupna_sirina = sum(stupac[1] for stupac in stupci)
    sirina_stop = pdfmetrics.stringWidth("STOP", "Helvetica-Bold", velicina)

    def zaglavlje_tablice() -> None:
        nonlocal y
        pdf.setFillColor(colors.HexColor("#e8edf3"))
        pdf.rect(margina, y - visina_zaglavlja, ukupna_sirina, visina_zaglavlja, fill=1, stroke=1)
        pdf.setFillColor(colors.black)
        pdf.setFont(font, velicina)
        x = margina
        for naziv, sirina, poravnanje in stupci:
            sirina_teksta = pdfmetrics.stringWidth(naziv, font, velicina)
            if poravnanje == "right":
                pdf.drawString(x + sirina - 5 - sirina_teksta, y - 13, naziv)
            else:
                pdf.drawString(x + 5, y - 13, naziv)
            x += sirina
        y -= visina_zaglavlja

    pdf.setTitle(naslov)
    pdf.setFont("Helvetica", 11)
    pdf.drawString(margina, y, naslov)
    y -= 18
    pdf.setFillColor(colors.HexColor("#9b1c1c"))
    pdf.setFont("Helvetica", velicina)
    pdf.drawString(
        margina, y, f"Ispis: {datetime.now().strftime('%d.%m.%Y. %H:%M:%S')}"
    )
    pdf.setFillColor(colors.black)
    y -= 14
    pdf.setFont(font, velicina)
    dodatno = []
    if korisnik.get("sumarija_naziv"):
        dodatno.append(f"Šumarija: {korisnik['sumarija_naziv']}")
    dodatno.append(f"Broj zapisa: {len(redovi)}")
    pdf.drawString(margina, y, " | ".join(dodatno))
    y -= 16
    zaglavlje_tablice()

    for red in redovi:
        blokiran = bool(red.get("kupac_blokiran"))
        broj = str(red.get("broj") or "-")
        kupac_linije = wrap_za_pdf(
            red.get("kupac") or "-", font, velicina, sirina_kupca_tekst
        )
        vrsta_linije = wrap_za_pdf(
            f"{red.get('vrsta') or '-'}-{red.get('klasa') or '-'}-{red.get('tip') or '-'}",
            font,
            velicina,
            sirina_vrste_tekst,
        )
        napomena_linije = (
            wrap_za_pdf(red.get("napomena") or "-", font, velicina, sirina_napomene_tekst)
            if pokazi_jn
            else ["-"]
        )
        broj_linija = max(len(kupac_linije), len(vrsta_linije), len(napomena_linije), 1)
        visina_retka = max(18, 6 + broj_linija * razmak_linija)
        if y < margina + visina_retka:
            pdf.showPage()
            y = visina_stranice - margina
            zaglavlje_tablice()
        pdf.setFont(font, velicina)
        pdf.rect(margina, y - visina_retka, ukupna_sirina, visina_retka, fill=0, stroke=1)
        x = margina
        if pokazi_jn:
            jn_tekst = skrati_za_pdf(
                red.get("jn_broj") or "-", font, velicina, sirina_jn - 10
            )
            pdf.drawString(x + 5, y - 13, jn_tekst)
            x += sirina_jn

        razmak = sirina_stop + 4 if blokiran else 0
        broj_tekst = skrati_za_pdf(
            broj, font, velicina, sirina_broja - 10 - razmak
        )
        pdf.drawString(x + 5, y - 13, broj_tekst)
        if blokiran:
            pdf.setFont("Helvetica-Bold", velicina)
            pdf.setFillColor(colors.HexColor("#9b1c1c"))
            pdf.drawString(
                x + 5 + pdfmetrics.stringWidth(broj_tekst, font, velicina) + 4,
                y - 13,
                "STOP",
            )
            pdf.setFillColor(colors.black)
            pdf.setFont(font, velicina)
        x += sirina_broja

        for indeks, linija in enumerate(kupac_linije):
            pdf.drawString(x + 5, y - 13 - indeks * razmak_linija, linija)
        x += sirina_kupca_stupac

        for indeks, linija in enumerate(vrsta_linije):
            pdf.drawString(x + 5, y - 13 - indeks * razmak_linija, linija)
        x += sirina_vrste_stupac

        for sirina, vrijednost in (
            (sirina_kolicine, mjera_za_pdf(red.get("kolicina"))),
            (sirina_preostalog, mjera_za_pdf(red.get("preostalo"))),
        ):
            sirina_teksta = pdfmetrics.stringWidth(vrijednost, font, velicina)
            pdf.drawString(x + sirina - 5 - sirina_teksta, y - 13, vrijednost)
            x += sirina

        if pokazi_jn:
            for indeks, linija in enumerate(napomena_linije):
                pdf.drawString(x + 5, y - 13 - indeks * razmak_linija, linija)
            x += sirina_napomene_stupac

        y -= visina_retka

    if not redovi:
        pdf.setFont(font, velicina)
        pdf.drawString(margina + 5, y - 13, prazna_poruka)
    pdf.save()
    return izlaz.getvalue()


def pdf_ugovori(redovi: list[dict[str, Any]], korisnik: dict[str, Any]) -> bytes:
    izlaz = BytesIO()
    velicina_stranice = landscape(A4)
    pdf = canvas.Canvas(izlaz, pagesize=velicina_stranice, pageCompression=0)
    sirina_stranice, visina_stranice = velicina_stranice
    margina = 30
    y = visina_stranice - margina
    font = "Vera"
    velicina = 8.5
    visina_zaglavlja = 20
    razmak_linija = 10
    stupci = [
        ("ID", 35, "left"),
        ("Kupac", 190, "left"),
        ("Vrsta", 90, "left"),
        ("Klasa", 55, "left"),
        ("Ugovoreno", 65, "right"),
        ("UGOVOR+IZJAVE", 75, "right"),
        ("Napisano disp.", 72, "right"),
        ("Za napisati disp.", 75, "right"),
        ("Za otpremiti", 70, "right"),
    ]
    ukupna_sirina = sum(s[1] for s in stupci)

    def zaglavlje_tablice() -> None:
        nonlocal y
        pdf.setFillColor(colors.HexColor("#e8edf3"))
        pdf.rect(margina, y - visina_zaglavlja, ukupna_sirina, visina_zaglavlja, fill=1, stroke=1)
        pdf.setFillColor(colors.black)
        pdf.setFont(font, velicina)
        x = margina
        for naziv, sirina, poravnanje in stupci:
            sirina_teksta = pdfmetrics.stringWidth(naziv, font, velicina)
            if poravnanje == "right":
                pdf.drawString(x + sirina - 4 - sirina_teksta, y - 13, naziv)
            else:
                pdf.drawString(x + 4, y - 13, naziv)
            x += sirina
        y -= visina_zaglavlja

    pdf.setTitle("Ispis ugovora")
    pdf.setFont("Helvetica", 11)
    pdf.drawString(margina, y, "Ispis ugovora")
    y -= 16
    pdf.setFillColor(colors.HexColor("#9b1c1c"))
    pdf.setFont("Helvetica", 8)
    pdf.drawString(margina, y, f"Ispis: {datetime.now().strftime('%d.%m.%Y. %H:%M:%S')} | Broj zapisa: {len(redovi)}")
    pdf.setFillColor(colors.black)
    y -= 14
    zaglavlje_tablice()

    for red in redovi:
        kupac_linije = wrap_za_pdf(red.get("kupac") or "-", font, velicina, 184)
        vrsta_linije = wrap_za_pdf(red.get("vrsta") or "-", font, velicina, 84)
        broj_linija = max(len(kupac_linije), len(vrsta_linije), 1)
        visina_retka = max(18, broj_linija * razmak_linija + 6)
        if y - visina_retka < margina:
            pdf.showPage()
            y = visina_stranice - margina
            zaglavlje_tablice()
        blokiran = bool(red.get("kupac_blokiran"))
        prag = float(red.get("ugovor_plus_izjave") or 0) * 0.1
        if blokiran:
            pdf.setFillColor(colors.HexColor("#ffe5e5"))
            pdf.rect(margina, y - visina_retka, ukupna_sirina, visina_retka, fill=1, stroke=0)
            pdf.setFillColor(colors.black)
        for idx in range(broj_linija):
            tekst_y = y - 12 - idx * razmak_linija
            x = margina
            vrijednosti = [
                (str(red.get("id") or "-"), 35, "left"),
                (kupac_linije[idx] if idx < len(kupac_linije) else "", 190, "left"),
                (vrsta_linije[idx] if idx < len(vrsta_linije) else "", 90, "left"),
                (str(red.get("klasa") or "-") if idx == 0 else "", 55, "left"),
                (mjera_za_pdf(red.get("kolicina_ugovorena")) if idx == 0 else "", 65, "right"),
                (mjera_za_pdf(red.get("ugovor_plus_izjave")) if idx == 0 else "", 75, "right"),
                (mjera_za_pdf(red.get("napisano_dispozicija")) if idx == 0 else "", 72, "right"),
                (mjera_za_pdf(red.get("za_napisati_disp")) if idx == 0 else "", 75, "right"),
                (mjera_za_pdf(red.get("za_otpremiti")) if idx == 0 else "", 70, "right"),
            ]
            for i, (tekst, sirina, poravnanje) in enumerate(vrijednosti):
                if idx == 0 and i in (7, 8):
                    val = float(red.get("za_napisati_disp") or 0) if i == 7 else float(red.get("za_otpremiti") or 0)
                    if val < prag:
                        pdf.setFillColor(colors.HexColor("#ffd8a8"))
                        pdf.rect(x, y - visina_retka, sirina, visina_retka, fill=1, stroke=0)
                        pdf.setFillColor(colors.black)
                if tekst:
                    sirina_teksta = pdfmetrics.stringWidth(tekst, font, velicina)
                    if poravnanje == "right":
                        pdf.drawString(x + sirina - 4 - sirina_teksta, tekst_y, tekst)
                    else:
                        pdf.drawString(x + 4, tekst_y, tekst)
                x += sirina
        pdf.setStrokeColor(colors.HexColor("#ccd3dc"))
        pdf.rect(margina, y - visina_retka, ukupna_sirina, visina_retka, fill=0, stroke=1)
        pdf.setStrokeColor(colors.black)
        y -= visina_retka

    pdf.save()
    return izlaz.getvalue()
