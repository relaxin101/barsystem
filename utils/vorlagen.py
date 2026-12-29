"""Mail-Vorlagen: Jinja-Dateien aus static/mail oder Vorlagen bei Brevo.

Eine Auswahl ist ein Text: "jinja:standard.html", "brevo:12" oder leer für
den Standard. Beide Arten bekommen dieselben Werte, z. B. {{ params.name }}.
"""

import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

STATIC = Path(__file__).resolve().parent.parent / "static"
ORDNER = STATIC / "mail"
LOGO = STATIC / "img" / "logo.png"

# Gelten, wenn style.css eine Farbe nicht als #rrggbb enthält
_STANDARDFARBEN = {
    "primary_light": "#F0EDF8",
    "primary_main": "#6B5B9E",
    "primary_secondary": "#D8D2EE",
    "text_dark": "#2A2737",
    "text_light": "#F7F5FC",
    "bs_success": "#5E8C6A",
    "bs_danger": "#B85C5C",
}


def jinja_dateien():
    return sorted(datei.name for datei in ORDNER.glob("*.html"))


def zerlegen(wert):
    """Gibt ("jinja", Dateiname), ("brevo", ID) oder (None, None) zurück. ValueError, wenn ungültig."""
    if not wert:
        return None, None
    art, _, ziel = wert.partition(":")
    if art == "jinja" and ziel in jinja_dateien():
        return art, ziel
    if art == "brevo" and ziel.isdigit():
        return art, int(ziel)
    raise ValueError(f"Vorlage nicht gefunden: {wert}")


def bezeichnung(wert):
    return (wert or "").replace("jinja:", "[Jinja] ").replace("brevo:", "[Brevo] ID ")


def farben():
    """Die Farben aus static/css/style.css. Mailprogramme kennen keine CSS-Variablen."""
    css = (STATIC / "css" / "style.css").read_text("utf-8")
    gefunden = re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})\s*;", css)
    return _STANDARDFARBEN | {name.replace("-", "_"): farbe for name, farbe in gefunden}


def _helligkeit(farbe):
    """Relative Leuchtdichte nach WCAG, 0 = schwarz, 1 = weiß."""
    kanaele = (int(farbe[i:i + 2], 16) / 255 for i in (1, 3, 5))
    r, g, b = (k / 12.92 if k <= 0.04045 else ((k + 0.055) / 1.055) ** 2.4 for k in kanaele)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def kontrast(a, b):
    hell, dunkel = sorted((_helligkeit(a), _helligkeit(b)), reverse=True)
    return (hell + 0.05) / (dunkel + 0.05)


def rendern(datei, params):
    palette = farben()

    def schrift_auf(hintergrund):
        return max(palette["text_dark"], palette["text_light"], key=lambda farbe: kontrast(farbe, hintergrund))

    umgebung = Environment(loader=FileSystemLoader(ORDNER), autoescape=True)
    return umgebung.get_template(datei).render(params=params, farben=palette, schrift_auf=schrift_auf)
