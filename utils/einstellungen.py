"""Einstellungen, die im Adminpanel geändert werden können.

Reihenfolge: Zeile in der Datenbank, dann Umgebungsvariable (.env), dann
Standardwert. Bestehende Standorte laufen also ohne Zutun aus ihrer .env weiter.

Gelesen wird pro Request bzw. Scheduler-Lauf frisch aus der Datenbank. app.config
ginge nicht: jeder der Gunicorn-Worker hat seine eigene Kopie.

Zugangsdaten (BREVO_SECRET, SMTP_*, IMAP_*) sind bewusst nicht hier, sie landen sonst in
jedem Datenbank-Backup. Siehe ENV_ONLY.
"""

import os
import re
from dataclasses import dataclass

from flask import g
from sqlalchemy import select

from models import db, Einstellung
from utils import vorlagen
from utils.zeit import utcnow


@dataclass(frozen=True)
class Definition:
    key: str
    label: str
    gruppe: str
    typ: str = "text"  # text, zahl, euro, regex, vorlage, ja_nein, adresse, adressen, iban
    standard: object = None
    superuser: bool = False
    minimum: int = None
    maximum: int = None
    laenge: int = None  # höchste Anzahl Zeichen
    hilfe: str = ""


MAX_EURO = 100000

GRUPPE_ALLGEMEIN = "Allgemein"
GRUPPE_AUSSENDUNGEN = "Aussendungen"
GRUPPE_BENACHRICHTIGUNGEN = "Benachrichtigungen"
GRUPPE_AUTO = "Auto-Aufbuchung"
GRUPPE_QR = "Überweisung per QR-Code"

DEFINITIONEN = {d.key: d for d in (
    Definition("SCHWAERZUNGS_TEXT", "Schwärzungstext", GRUPPE_ALLGEMEIN, standard="Du bist geschwärzt!"),
    Definition(
        "MINDEST_GUTHABEN", "Standard-Schwärzungslimit (€)", GRUPPE_ALLGEMEIN, typ="euro",
        hilfe="Gilt für neue Mitglieder, z. B. -50. Leer heißt: kein Limit.",
    ),
    Definition(
        "HOTLIST_DAYS", "Hotlist (Tage)", GRUPPE_ALLGEMEIN, typ="zahl", standard=14, minimum=1, maximum=3650,
        hilfe="Wer in dieser Zeit gebucht hat, steht in der Barliste weiter oben.",
    ),
    Definition(
        "RANKING_DEFAULT_STUNDEN", "Ranking-Zeitraum (Stunden)", GRUPPE_ALLGEMEIN, typ="zahl",
        standard=24, minimum=1, maximum=87600,
    ),
    Definition(
        "RANKING_CONFIG_TTL_STUNDEN", "Ranking-Auswahl gilt (Stunden)", GRUPPE_ALLGEMEIN, typ="zahl",
        standard=12, minimum=1, maximum=87600,
    ),

    Definition("BREVO_SENDER_MAIL", "Absender-Adresse", GRUPPE_AUSSENDUNGEN, superuser=True, hilfe="Bei Brevo muss sie freigeschaltet sein, bei SMTP zum Login passen."),
    Definition("BREVO_SENDER_NAME", "Absender-Name", GRUPPE_AUSSENDUNGEN, superuser=True),
    Definition(
        "ANTWORT_ADRESSE", "Antworten an", GRUPPE_AUSSENDUNGEN, typ="adresse", superuser=True,
        hilfe="Hierhin gehen Antworten auf alle Mails. Leer heißt: an die Absender-Adresse.",
    ),
    Definition(
        "BREVO_TEMPLATE", "Standard-Vorlage", GRUPPE_AUSSENDUNGEN, typ="vorlage", standard="jinja:standard.html",
        superuser=True, hilfe="Gilt für Aussendungen ohne eigene Vorlage.",
    ),
    Definition(
        "SMTP_MAILS_PRO_MINUTE", "SMTP: Mails pro Minute", GRUPPE_AUSSENDUNGEN, typ="zahl", standard=5,
        superuser=True, minimum=1, maximum=100,
        hilfe="Viele Mailserver sperren bei zu vielen Mails. Gilt nicht für die Brevo-API.",
    ),

    Definition(
        "MAIL_BEI_SCHWAERZUNG", "Mail bei Schwärzung", GRUPPE_BENACHRICHTIGUNGEN, typ="ja_nein", standard=0,
        hilfe="Einmal, sobald ein Mitglied geschwärzt wird.",
    ),
    Definition(
        "VORLAGE_SCHWAERZUNG", "Vorlage bei Schwärzung", GRUPPE_BENACHRICHTIGUNGEN, typ="vorlage",
        standard="jinja:schwaerzung.html",
    ),
    Definition(
        "MAIL_BEI_AUFBUCHUNG", "Mail bei Aufbuchung", GRUPPE_BENACHRICHTIGUNGEN, typ="ja_nein", standard=0,
        hilfe="Bei automatischen und manuellen Aufbuchungen, nicht beim Excel-Import.",
    ),
    Definition(
        "VORLAGE_AUFBUCHUNG", "Vorlage bei Aufbuchung", GRUPPE_BENACHRICHTIGUNGEN, typ="vorlage",
        standard="jinja:aufbuchung.html",
    ),
    Definition(
        "ADMIN_ADRESSEN", "Admin-Adressen", GRUPPE_BENACHRICHTIGUNGEN, typ="adressen",
        hilfe="Bekommen eine Mail, wenn eine Aussendung fehlschlägt. Mehrere mit Komma trennen, leer heißt: keine Mail.",
    ),

    Definition(
        "AUTO_SENDER", "Absender der Bank", GRUPPE_AUTO, superuser=True,
        hilfe="Pflichtfeld, z. B. noreply@sparkasse.at. Geprüft wird nur der Absender-Header, nicht ob die Mail echt ist.",
    ),
    Definition("AUTO_BETREFF", "Filter: Betreff", GRUPPE_AUTO, superuser=True, hilfe="Leer heißt: kein Filter."),
    Definition("AUTO_KONTO_REGEX", "Regex für das Konto", GRUPPE_AUTO, typ="regex", superuser=True, hilfe="Leer deaktiviert die Auto-Aufbuchung."),
    Definition("AUTO_KONTO_GROUP", "Gruppe im Konto-Regex", GRUPPE_AUTO, typ="zahl", standard=1, superuser=True, minimum=0),
    Definition("AUTO_BETRAG_REGEX", "Regex für den Betrag", GRUPPE_AUTO, typ="regex", superuser=True, hilfe="Leer deaktiviert die Auto-Aufbuchung."),
    Definition("AUTO_BETRAG_GROUP", "Gruppe im Betrag-Regex", GRUPPE_AUTO, typ="zahl", standard=1, superuser=True, minimum=0),

    Definition(
        "QR_IBAN", "IBAN", GRUPPE_QR, typ="iban", superuser=True,
        hilfe="Ohne IBAN und Empfänger gibt es keinen QR-Code.",
    ),
    Definition("QR_EMPFAENGER", "Empfänger", GRUPPE_QR, superuser=True, laenge=70, hilfe="Name des Kontos."),
    Definition(
        "QR_ZWECK", "Verwendungszweck", GRUPPE_QR, superuser=True, standard="BS {name}", laenge=70,
        hilfe="{name} wird ersetzt. Muss zum Regex der Auto-Aufbuchung passen.",
    ),
    Definition(
        "QR_AUFSCHLAG", "Aufschlag auf die Schulden (€)", GRUPPE_QR, typ="euro", standard=10, superuser=True, minimum=0,
    ),
    Definition(
        "QR_STANDARDBETRAG", "Betrag ohne Schulden (€)", GRUPPE_QR, typ="euro", standard=20, superuser=True, minimum=1,
    ),
)}

_REGEX_GRUPPEN = (
    ("AUTO_KONTO_REGEX", "AUTO_KONTO_GROUP"),
    ("AUTO_BETRAG_REGEX", "AUTO_BETRAG_GROUP"),
)

# Nur in der .env änderbar, im Adminpanel nur sichtbar. Geheime Werte
# werden nie angezeigt, nur ob sie gesetzt sind.
ENV_ONLY = {
    "APP_TIMEZONE": False,
    "APP_PORT": False,
    "ADMIN_USERNAME": False,
    "ADMIN_PASSWORD": True,
    "FLASK_DEBUG": False,
    "FLASK_SECRET_KEY": True,
    "DATABASE_HOST": False,
    "DATABASE_PORT": False,
    "DATABASE_NAME": False,
    "DATABASE_USERNAME": False,
    "DATABASE_PASSWORD": True,
    "BREVO_SECRET": True,
    "SMTP_HOST": False,
    "SMTP_PORT": False,
    "SMTP_USER": False,
    "SMTP_PASSWORD": True,
    "IMAP_HOST": False,
    "IMAP_PORT": False,
    "IMAP_USER": False,
    "IMAP_PASSWORD": True,
}


def _db_werte():
    if "einstellungen" not in g:
        g.einstellungen = dict(
            db.session.execute(select(Einstellung.key, Einstellung.value)).all()
        )
    return g.einstellungen


def rohwert(key):
    """Aktueller Wert als Text, so wie er im Formular steht."""
    standard = DEFINITIONEN[key].standard
    werte = _db_werte()
    if key in werte:
        wert = werte[key] or ""  # das Excel-Backup macht aus "" None
    else:
        wert = os.environ.get(key)
    if DEFINITIONEN[key].typ == "vorlage" and (wert or "").isdigit():
        wert = f"brevo:{int(wert)}" if int(wert) else ""  # bis v2.3 stand hier nur die Brevo-ID
    if wert is None or (DEFINITIONEN[key].typ == "vorlage" and not wert):
        return "" if standard is None else str(standard)
    return wert


def einstellung(key):
    """Aktueller Wert im passenden Typ. Euro-Beträge kommen in Cent zurück."""
    definition = DEFINITIONEN[key]
    wert = rohwert(key)
    if definition.typ == "zahl":
        return int(wert) if wert else definition.standard
    if definition.typ == "ja_nein":
        return wert == "1"
    if definition.typ == "adressen":
        return adressen(wert)
    if definition.typ == "euro":
        return round(float(wert.replace(",", ".")) * 100) if wert else None
    return wert


def quelle(key):
    if key in _db_werte():
        return "geändert"
    return ".env" if key in os.environ else "Standard"


def adressen(wert):
    """"a@x.at, b@x.at" -> Liste ohne Leerzeichen und Doppelte."""
    return list(dict.fromkeys(a.strip() for a in wert.split(",") if a.strip()))


def iban_gueltig(iban):
    """Prüfziffer nach ISO 13616: Buchstaben als Zahlen, Rest bei 97 muss 1 sein."""
    iban = iban.replace(" ", "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", iban):
        return False
    return int("".join(str(int(zeichen, 36)) for zeichen in iban[4:] + iban[:4])) % 97 == 1


def _fehler_im_wert(definition, wert):
    if definition.laenge and len(wert) > definition.laenge:
        return f"Höchstens {definition.laenge} Zeichen."
    if definition.key == "QR_ZWECK" and "{name}" not in wert:
        return "{name} fehlt, sonst lässt sich die Überweisung keinem Mitglied zuordnen."
    if definition.typ == "zahl":
        try:
            zahl = int(wert)
        except ValueError:
            return "Bitte eine ganze Zahl eingeben."
        if definition.minimum is not None and zahl < definition.minimum:
            return f"Der Wert muss mindestens {definition.minimum} sein."
        if definition.maximum is not None and zahl > definition.maximum:
            return f"Der Wert darf höchstens {definition.maximum} sein."
    elif definition.typ == "euro" and wert:
        try:
            betrag = float(wert.replace(",", "."))
        except ValueError:
            return "Bitte einen Betrag eingeben, z. B. -50."
        if not abs(betrag) <= MAX_EURO:  # so herum fällt auch nan durch
            return f"Der Betrag muss zwischen -{MAX_EURO} und {MAX_EURO} liegen."
        if definition.minimum is not None and betrag < definition.minimum:
            return f"Der Betrag muss mindestens {definition.minimum} € sein."
    elif definition.typ == "iban" and wert and not iban_gueltig(wert):
        return "Diese IBAN stimmt nicht, bitte auf Tippfehler prüfen."
    elif definition.typ in ("adresse", "adressen"):
        liste = adressen(wert) if definition.typ == "adressen" else [wert] if wert else []
        falsch = [a for a in liste if not re.fullmatch(r"[^@\s,]+@[^@\s,]+\.[^@\s,]+", a)]
        if falsch:
            return f"Keine gültige E-Mail-Adresse: {', '.join(falsch)}"
    elif definition.typ == "ja_nein" and wert not in ("0", "1"):
        return "Bitte 0 oder 1 angeben."
    elif definition.typ == "vorlage":
        try:
            vorlagen.zerlegen(wert)
        except ValueError as e:
            return str(e)
    elif definition.typ == "regex":
        try:
            re.compile(wert)
        except re.error as e:
            return f"Ungültiger regulärer Ausdruck: {e}"
    return None


def pruefen(aenderungen):
    """Gibt {key: Fehlertext} zurück. Ein kaputter Regex würde sonst erst den Job treffen."""
    fehler = {}
    for key, wert in aenderungen.items():
        meldung = _fehler_im_wert(DEFINITIONEN[key], wert)
        if meldung:
            fehler[key] = meldung

    for regex_key, gruppe_key in _REGEX_GRUPPEN:
        if not {regex_key, gruppe_key} & aenderungen.keys() or {regex_key, gruppe_key} & fehler.keys():
            continue
        regex = aenderungen.get(regex_key, rohwert(regex_key))
        gruppe = aenderungen.get(gruppe_key, rohwert(gruppe_key))
        if not regex or not gruppe:
            continue
        try:
            anzahl = re.compile(regex).groups
        except re.error:  # unveränderter Wert aus der .env
            continue
        if int(gruppe) > anzahl:
            fehler[gruppe_key] = f"Der Regex hat nur {anzahl} Gruppe(n)."
    return fehler


def speichern(aenderungen, benutzer):
    for key, wert in aenderungen.items():
        if DEFINITIONEN[key].typ == "euro":
            wert = wert.replace(",", ".")
        zeile = db.session.get(Einstellung, key) or Einstellung(key=key)
        zeile.value = wert
        zeile.updated_at = utcnow()
        zeile.updated_by = benutzer
        db.session.add(zeile)
    db.session.commit()
    g.pop("einstellungen", None)


def zuruecksetzen(key):
    zeile = db.session.get(Einstellung, key)
    if zeile:
        db.session.delete(zeile)
        db.session.commit()
    g.pop("einstellungen", None)


def env_status():
    """(Name, angezeigter Wert) für alles, was nur in der .env geändert werden kann."""
    status = []
    for key, geheim in ENV_ONLY.items():
        wert = os.environ.get(key)
        if geheim:
            status.append((key, "gesetzt" if wert else "fehlt"))
        else:
            status.append((key, wert or "—"))
    return status
