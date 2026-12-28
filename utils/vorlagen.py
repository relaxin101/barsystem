"""Mail-Vorlagen: Jinja-Dateien aus static/mail oder Vorlagen bei Brevo.

Eine Auswahl ist ein Text: "jinja:standard.html", "brevo:12" oder leer für
den Standard. Beide Arten bekommen dieselben Werte, z. B. {{ params.name }}.
"""

from pathlib import Path

from jinja2 import Environment, FileSystemLoader

ORDNER = Path(__file__).resolve().parent.parent / "static" / "mail"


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


def rendern(datei, params):
    umgebung = Environment(loader=FileSystemLoader(ORDNER), autoescape=True)
    return umgebung.get_template(datei).render(params=params)
