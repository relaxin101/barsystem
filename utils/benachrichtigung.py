"""Guthaben und Schwärzung ändern, samt Mail an das Mitglied.

Alle Stellen, die ``guthaben`` oder ``blacklist`` ändern, laufen hier durch.
Die Mail kommt nur in die Warteschlange, in derselben Transaktion wie die
Buchung. Der Aufrufer sperrt das Mitglied und committet.
"""

import logging

from utils.admin import calc_blacklist
from utils.brevo import _eur
from utils.einstellungen import einstellung
from utils.mails import einreihen, versand_eingerichtet, vorlage_waehlen, werte_fuer

logger = logging.getLogger(__name__)


def guthaben_aendern(mitglied, betrag, bestaetigen=False):
    """Bucht betrag (Cent). bestaetigen: Mail über die Aufbuchung schicken."""
    war_geschwaerzt = mitglied.blacklist
    neu_geschwaerzt = calc_blacklist(mitglied, betrag)
    mitglied.guthaben += betrag
    blacklist_setzen(mitglied, neu_geschwaerzt)

    if bestaetigen and betrag > 0:
        nachricht = f"Dir wurden {_eur(betrag)} aufgebucht."
        if war_geschwaerzt and not neu_geschwaerzt:
            nachricht += "\nDeine Schwärzung ist aufgehoben."
        elif neu_geschwaerzt:
            nachricht += f"\nDeine Schwärzung gilt noch, bis dein Guthaben mindestens {_eur(0)} erreicht."
        _melden("aufbuchung", mitglied, f"Aufbuchung: {_eur(betrag)}", nachricht)


def blacklist_setzen(mitglied, blacklist):
    """Meldet nur den Wechsel auf geschwärzt, nicht jeden weiteren Aufruf."""
    neu_geschwaerzt = blacklist and not mitglied.blacklist
    mitglied.blacklist = blacklist
    if neu_geschwaerzt:
        nachricht = "Du bist geschwärzt und kannst derzeit nichts buchen."
        if mitglied.guthaben < 0:
            nachricht += f"\nSobald dein Guthaben wieder mindestens {_eur(0)} beträgt, wird die Schwärzung aufgehoben."
        _melden("schwaerzung", mitglied, "Du bist geschwärzt", nachricht)


def _melden(art, mitglied, betreff, nachricht):
    try:
        if not einstellung(f"MAIL_BEI_{art.upper()}") or not mitglied.email or not versand_eingerichtet():
            return
        vorlage = vorlage_waehlen(einstellung(f"VORLAGE_{art.upper()}"))
        einreihen(art, mitglied.email, mitglied.name, betreff, werte_fuer(mitglied, nachricht, vorlage))
    except Exception:
        # Zum Beispiel ein Tippfehler in der .env: Die Buchung geht vor
        logger.exception("Mail (%s) für Mitglied #%s nicht erstellt", art, mitglied.id)
