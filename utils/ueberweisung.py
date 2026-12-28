"""QR-Code für Banking-Apps (EPC-Format), passend zur Auto-Aufbuchung."""

import io
import logging
from decimal import Decimal

import segno.helpers
from markupsafe import Markup

from utils.admin import suche_mitglied
from utils.brevo import _eur
from utils.einstellungen import einstellung, iban_gueltig

logger = logging.getLogger(__name__)


def qr_eingerichtet():
    return (
        iban_gueltig(einstellung("QR_IBAN"))
        and bool(einstellung("QR_EMPFAENGER"))
        and "{name}" in einstellung("QR_ZWECK")
    )


def betrag_fuer(guthaben):
    """Cent. Im Minus die Schulden plus Aufschlag, das hebt jede Schwärzung auf. Sonst der Standardbetrag."""
    if guthaben < 0:
        return -guthaben + (einstellung("QR_AUFSCHLAG") or 0)
    return einstellung("QR_STANDARDBETRAG") or 2000


def verwendungszweck(mitglied):
    """Text, den die Auto-Aufbuchung wieder genau diesem Mitglied zuordnet, sonst None.

    Sie sucht nach Teilen von Name und Nickname und nimmt den ersten Treffer:
    "Max" landet bei "Anna Max", wenn es beide gibt.
    """
    for name in (mitglied.name, mitglied.nickname):
        treffer = suche_mitglied(name.strip(), limit=2) if name and name.strip() else []
        gleichnamig = len(treffer) == 2 and treffer[0].name == treffer[1].name
        if treffer and treffer[0].id == mitglied.id and not gleichnamig:
            return einstellung("QR_ZWECK").replace("{name}", name.strip())
    return None


def qr_code(betrag, zweck):
    return segno.helpers.make_epc_qr(
        name=einstellung("QR_EMPFAENGER"), iban=einstellung("QR_IBAN").replace(" ", ""),
        amount=Decimal(betrag) / 100, text=zweck,
    )


def fuer_buchen_seite(mitglied):
    """Werte für das Pop-up oder None, wenn der QR-Code nicht eingerichtet ist."""
    if not qr_eingerichtet():
        return None
    try:
        betrag = betrag_fuer(mitglied.guthaben)
        zweck = verwendungszweck(mitglied)
        svg = qr_code(betrag, zweck).svg_inline(scale=6, light="white") if zweck else None
        return {"betrag": betrag, "zweck": zweck, "svg": svg}
    except ValueError:  # z. B. zu langer Name oder Tippfehler in der .env: Buchen muss trotzdem gehen
        logger.exception("QR-Code für Mitglied #%d nicht erstellbar", mitglied.id)
        return {"svg": None}


def fuer_mail(mitglied, betrag):
    """Gibt (PNG, HTML mit den Zahlungsdaten) zurück oder (None, None). Ohne Code geht die Mail trotzdem raus."""
    zweck = verwendungszweck(mitglied) if mitglied and qr_eingerichtet() else None
    if not zweck:
        return None, None
    png = io.BytesIO()
    try:
        qr_code(betrag, zweck).save(png, kind="png", scale=6)
    except ValueError:
        logger.exception("QR-Code für Mitglied #%d nicht erstellbar", mitglied.id)
        return None, None
    html = Markup("Betrag: {}<br>An: {}<br>IBAN: {}<br>Verwendungszweck: {}").format(
        _eur(betrag), einstellung("QR_EMPFAENGER"), einstellung("QR_IBAN"), zweck,
    )
    return png.getvalue(), html
