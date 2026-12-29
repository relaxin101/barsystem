"""Rhythmus und nächster Termin einer Aussendung.

Gespeichert in ``aussendung.frequenz``:
    "14"        alle 14 Tage
    "woche:0"   jeden Montag (0 = Montag, 6 = Sonntag)
    "monat:31"  monatlich am 31., in kurzen Monaten am letzten Tag

Bis v2.3 gab es auch Wörter wie "monthly", sie gelten weiter als feste Tage.
"""

import calendar
from datetime import datetime, time, timedelta, timezone

from utils.zeit import LOCAL_TZ

MAX_TAGE = 3650
WOCHENTAGE = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
STANDARD_UHRZEIT = time(10, 0)

_ALTE_WOERTER = {"daily": 1, "weekly": 7, "monthly": 30, "yearly": 365}
_GRENZEN = {"tage": (1, MAX_TAGE), "woche": (0, 6), "monat": (1, 31)}


def zerlegen(frequenz):
    """Gibt (art, zahl) zurück, z. B. ("woche", 0). ValueError, wenn ungültig."""
    frequenz = str(frequenz).strip()
    if frequenz in _ALTE_WOERTER:
        return "tage", _ALTE_WOERTER[frequenz]
    art, trenner, zahl = frequenz.partition(":")
    if not trenner:
        art, zahl = "tage", frequenz
    if art not in _GRENZEN:
        raise ValueError(f"Unbekannter Rhythmus: {frequenz}")
    zahl = int(zahl)
    minimum, maximum = _GRENZEN[art]
    if not minimum <= zahl <= maximum:
        raise ValueError(f"Rhythmus außerhalb von {minimum} bis {maximum}: {frequenz}")
    return art, zahl


def zerlegen_oder_woechentlich(frequenz):
    """Wie zerlegen, aber alte ungültige Werte ("0", Freitext) zählen als 7 Tage."""
    try:
        return zerlegen(frequenz)
    except ValueError:
        return "tage", 7


def intervall_tage(frequenz):
    """Längster Abstand zwischen zwei Terminen in Tagen."""
    art, zahl = zerlegen_oder_woechentlich(frequenz)
    return {"tage": zahl, "woche": 7, "monat": 31}[art]


def rhythmus_text(frequenz):
    art, zahl = zerlegen_oder_woechentlich(frequenz)
    if art == "woche":
        return f"jeden {WOCHENTAGE[zahl]}"
    if art == "monat":
        return f"monatlich am {zahl}."
    return "täglich" if zahl == 1 else f"alle {zahl} Tage"


def naechster_termin(frequenz, geplant, jetzt):
    """Erster Termin nach ``geplant``, der in der Zukunft liegt.

    Gerechnet wird ab dem geplanten Termin, damit sich nichts verschiebt, wenn
    ein Versand verspätet lief. Die Uhrzeit bleibt in Ortszeit gleich.
    """
    art, zahl = zerlegen_oder_woechentlich(frequenz)
    start = geplant.astimezone(LOCAL_TZ)
    heute = jetzt.astimezone(LOCAL_TZ).date()

    def passt(tag):
        if art == "woche":
            return tag.weekday() == zahl
        if art == "monat":
            return tag.day == min(zahl, calendar.monthrange(tag.year, tag.month)[1])
        return (tag - start.date()).days % zahl == 0

    tag = max(start.date() + timedelta(days=1), heute)
    while True:
        termin = datetime.combine(tag, start.time(), tzinfo=LOCAL_TZ)
        if passt(tag) and termin > jetzt:
            return termin.astimezone(timezone.utc)
        tag += timedelta(days=1)


def erster_termin(frequenz, jetzt):
    """Vorschlag für neue Aussendungen: ab morgen, um 10 Uhr."""
    art, _ = zerlegen_oder_woechentlich(frequenz)
    heute = datetime.combine(jetzt.astimezone(LOCAL_TZ).date(), STANDARD_UHRZEIT, tzinfo=LOCAL_TZ)
    if art == "tage":
        return (heute + timedelta(days=1)).astimezone(timezone.utc)
    return naechster_termin(frequenz, heute, jetzt)
