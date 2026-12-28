"""
Versand ueber Brevo und die Werte, die in den Mails stehen.
"""
from itertools import groupby

import requests
from markupsafe import escape
from sqlalchemy import func, case
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from config import BREVO_SECRET
from models import db, Buchung, Artikel
from utils.einstellungen import einstellung


class NichtErreichbar(Exception):
    """Die Mail ist sicher nicht angekommen, ein spaeterer Versuch ist erlaubt."""


class MailAbgelehnt(Exception):
    """Die Mail wurde endgueltig abgelehnt."""


def _eur(cents):
    return f"€ {cents / 100:.2f}".replace(".", ",")


def _resolve_template(template_override=None):
    """Gibt die Template-ID zurueck - Ueberschreibung hat Vorrang."""
    if template_override is not None:
        return int(template_override)
    return einstellung("BREVO_TEMPLATE")


def _get_verbrauch(mitglied_ids, since):
    """
    Gibt {mitglied_id: HTML-Tabelle} mit dem Verbrauch seit 'since' zurueck.
    Nur nicht-stornierte Buchungen mit einem Artikel (keine manuellen Aufbuchungen).
    """
    rows = (
        db.session.query(
            Buchung.mitglied_id,
            Artikel.name,
            func.sum(Buchung.menge).label("menge"),
            Buchung.preis_pro_einheit,
        )
        .join(Artikel, Artikel.id == Buchung.artikel_id)
        .filter(
            Buchung.mitglied_id.in_(mitglied_ids),
            Buchung.zeitstempel >= since,
            Buchung.storno == False,
        )
        .group_by(Buchung.mitglied_id, Artikel.name, Buchung.preis_pro_einheit)
        .order_by(Buchung.mitglied_id, Artikel.name)
        .all()
    )
    return {
        mitglied_id: _verbrauch_tabelle(gruppe)
        for mitglied_id, gruppe in groupby(rows, key=lambda row: row.mitglied_id)
    }


def _verbrauch_tabelle(rows):
    td = "padding:3px 12px 3px 0;vertical-align:top;"
    td_r = "padding:3px 0 3px 12px;text-align:right;vertical-align:top;"
    sep = "border-top:1px solid #000;padding:0;"

    html = (
        '<table style="border-collapse:collapse;font-family:inherit;">'
        "<thead><tr>"
        f'<th style="text-align:left;{td}border-bottom:1px solid #000;">Artikel</th>'
        f'<th style="text-align:right;padding:3px 12px;border-bottom:1px solid #000;">Menge</th>'
        f'<th style="text-align:right;padding:3px 12px;border-bottom:1px solid #000;">Preis/St.</th>'
        f'<th style="text-align:right;{td_r}border-bottom:1px solid #000;">Gesamt</th>'
        "</tr></thead><tbody>"
    )
    for row in rows:
        gesamt_cents = row.menge * row.preis_pro_einheit
        html += (
            "<tr>"
            f'<td style="{td}">{escape(row.name)}</td>'
            f'<td style="text-align:right;padding:3px 12px;">{int(row.menge)}</td>'
            f'<td style="text-align:right;padding:3px 12px;">{_eur(row.preis_pro_einheit)}</td>'
            f'<td style="{td_r}">{_eur(gesamt_cents)}</td>'
            "</tr>"
        )
    html += (
        "<tr>"
        f'<td style="{sep}"></td>'
        f'<td style="{sep}"></td>'
        f'<td style="{sep}"></td>'
        f'<td style="{sep}"></td>'
        "</tr>"
        "</tbody></table>"
    )
    return html


def _get_summen(mitglied_ids, since):
    """Gibt {mitglied_id: (gutschrift_str, abbuchung_str)} der Periode im Format '€ 0,00' zurueck."""
    rows = (
        db.session.query(
            Buchung.mitglied_id,
            func.sum(case((Buchung.gesamtpreis > 0, Buchung.gesamtpreis), else_=0)).label("gutschrift"),
            func.sum(case((Buchung.gesamtpreis < 0, -Buchung.gesamtpreis), else_=0)).label("abbuchung"),
        )
        .filter(
            Buchung.mitglied_id.in_(mitglied_ids),
            Buchung.zeitstempel >= since,
            Buchung.storno == False,
        )
        .group_by(Buchung.mitglied_id)
        .all()
    )
    return {row.mitglied_id: (_eur(row.gutschrift), _eur(row.abbuchung)) for row in rows}


def _nie_angekommen(fehler):
    """True, wenn schon der Verbindungsaufbau scheiterte. Nur dann ist ein neuer Versuch sicher."""
    ursache = getattr(fehler.args[0], "reason", None) if fehler.args else None
    return isinstance(ursache, (NewConnectionError, ConnectTimeoutError))


def single_mail(subject, recipient_mail, recipient_name, message, amount,
                verbrauch=None, gutschrift=None, abbuchung=None, template=None):
    """Sendet eine einzelne E-Mail via Brevo.

    Wirft NichtErreichbar oder MailAbgelehnt. Bei jeder anderen Exception ist
    unklar, ob die Mail angekommen ist.
    """
    inhalt = {
        "sender": {
            "email": einstellung("BREVO_SENDER_MAIL"),
            "name": einstellung("BREVO_SENDER_NAME"),
        },
        "subject": subject,
        "templateId": _resolve_template(template),
        "params": {
            "title": subject,
            "name": recipient_name,
            "amount": amount,
            # Unser eigenes HTML, die Vorlage muss es mit |safe einsetzen. Deshalb hier
            # escapen. Alle anderen Parameter escapet Brevo selbst.
            "message": str(escape(message)).replace("\n", "<br>"),
            "verbrauch": verbrauch or "",
            "gutschrift": gutschrift or "€ 0,00",
            "abbuchung": abbuchung or "€ 0,00",
        },
        "to": [{"email": recipient_mail, "name": recipient_name}],
    }
    try:
        response = requests.post(
            url="https://api.brevo.com/v3/smtp/email",
            timeout=10,
            headers={"api-key": BREVO_SECRET},
            json=inhalt,
        )
    except requests.ConnectionError as e:
        if _nie_angekommen(e):
            raise NichtErreichbar("Brevo ist nicht erreichbar.") from e
        raise

    if response.status_code == 429:
        raise NichtErreichbar("Brevo: zu viele Anfragen.")
    if 400 <= response.status_code < 500:
        raise MailAbgelehnt(f"Brevo {response.status_code}: {response.text[:300]}")
    response.raise_for_status()
