"""Warteschlange und Protokoll für alle Mails (Tabelle ``mail``).

Wer eine Mail auslöst, legt sie mit ``einreihen`` in derselben Transaktion ab.
Gesendet wird nur vom Scheduler, eine Buchung wartet also nie auf den
Mailserver. Vor dem Senden wird die Mail als "laeuft" gespeichert: Bricht der
Prozess ab, ist sie danach "unklar" und geht nicht noch einmal raus.
"""

import base64
import json
import logging
import re
from collections import Counter
from datetime import timedelta

from markupsafe import Markup, escape
from sqlalchemy import and_, case, func, or_, select

import config
from models import db, Buchung, Mail, Mitglied
from utils import vorlagen
from utils.brevo import (
    MailAbgelehnt,
    NichtErreichbar,
    SpaeterNochmal,
    _eur,
    _get_summen,
    _get_verbrauch,
    brevo_senden,
)
from utils.einstellungen import einstellung
from utils.smtp import smtp_senden
from utils.ueberweisung import betrag_fuer, fuer_mail
from utils.zeit import LOCAL_TZ, utcnow

logger = logging.getLogger(__name__)

# Ältere offene Mails verfallen, z. B. nach dem Einspielen eines Datenbank-Dumps
MAX_ALTER = timedelta(hours=24)
MAX_PRO_LAUF = 100
# Danach bleiben nur Betreff, Status und Anzahl
AUFBEWAHRUNG = timedelta(days=90)


def versand_eingerichtet():
    return bool(config.SMTP_HOST or config.BREVO_SECRET)


def einreihen(art, empfaenger, name, betreff, daten, erstellt_am=None):
    """Legt eine Mail in die Warteschlange. Der Aufrufer committet."""
    db.session.add(Mail(
        art=art,
        erstellt_am=erstellt_am or utcnow(),
        status="offen" if empfaenger else "ohne_adresse",
        empfaenger=empfaenger or None,
        empfaenger_name=name,
        betreff=betreff,
        daten=json.dumps(daten, ensure_ascii=False),
    ))


def werte_fuer(mitglied, nachricht, vorlage):
    """Inhalt einer Mail an ein Mitglied. Im Minus oder geschwärzt kommt ein QR-Code zum Überweisen dazu."""
    werte = {"nachricht": nachricht, "vorlage": vorlage, "guthaben": _eur(mitglied.guthaben)}
    if mitglied.guthaben < 0 or mitglied.blacklist:
        # Der Code selbst entsteht erst beim Senden, eine Buchung soll darauf nicht warten
        werte["qr"] = {"mitglied_id": mitglied.id, "betrag": betrag_fuer(mitglied.guthaben)}
    return werte


# ---------------------------------------------------------------------------
# Aussendungen
# ---------------------------------------------------------------------------

def empfaenger_abfrage(alle_mitglieder, member_days):
    """Aktive Mitglieder: alle, die Konsumenten der letzten Tage oder (0 Tage) die geschwärzten."""
    abfrage = Mitglied.query.filter_by(aktiv=True)
    if alle_mitglieder:
        return abfrage
    if member_days and member_days > 0:
        return abfrage.filter(Mitglied.id.in_(
            select(Buchung.mitglied_id).where(
                Buchung.zeitstempel >= utcnow() - timedelta(days=member_days),
                Buchung.storno.is_(False),
            )
        ))
    return abfrage.filter_by(blacklist=True)


def anzahl_mit_adresse(alle_mitglieder, member_days):
    return empfaenger_abfrage(alle_mitglieder, member_days).filter(Mitglied.email != "").count()


def versand_einreihen(betreff, nachricht, alle_mitglieder, member_days, vorlage):
    """Reiht eine Mail je Empfänger ein. Der Aufrufer committet."""
    mitglieder = empfaenger_abfrage(alle_mitglieder, member_days).order_by(Mitglied.name).all()
    vorlage = vorlage_waehlen(vorlage)
    verbrauch, summen = {}, {}
    if not alle_mitglieder and member_days:
        ids = [m.id for m in mitglieder]
        since = utcnow() - timedelta(days=member_days)
        verbrauch, summen = _get_verbrauch(ids, since), _get_summen(ids, since)

    jetzt = utcnow()
    for m in mitglieder:
        gutschrift, abbuchung = summen.get(m.id, (None, None))
        einreihen("aussendung", m.email, m.name, betreff, {
            **werte_fuer(m, nachricht, vorlage),
            "verbrauch": verbrauch.get(m.id),
            "gutschrift": gutschrift,
            "abbuchung": abbuchung,
        }, erstellt_am=jetzt)


def vorlage_von(aussendung):
    if aussendung.mail_vorlage:
        return f"jinja:{aussendung.mail_vorlage}"
    return f"brevo:{aussendung.brevo_template}" if aussendung.brevo_template else ""


def aussendung_einreihen(aussendung):
    """Reiht eine gespeicherte Aussendung ein. Der Aufrufer committet."""
    versand_einreihen(
        aussendung.subject, aussendung.message, aussendung.alle_mitglieder,
        aussendung.member_days, vorlage_von(aussendung),
    )
    aussendung.last_run = utcnow()


# ---------------------------------------------------------------------------
# Versand
# ---------------------------------------------------------------------------

def vorlage_waehlen(vorlage):
    """Die Vorlage, die wirklich verwendet wird. Brevo-Vorlagen gibt es nur über die Brevo-API."""
    vorlage = vorlage or einstellung("BREVO_TEMPLATE")
    if config.SMTP_HOST and vorlage.startswith("brevo:"):
        return "jinja:standard.html"
    return vorlage


def single_mail(subject, recipient_mail, recipient_name, message, amount,
                verbrauch=None, gutschrift=None, abbuchung=None, template=None, qr_png=None, qr_text=None):
    """Sendet eine Mail über SMTP oder die Brevo-API. Fehler wie in brevo_senden."""
    if not versand_eingerichtet():
        raise NichtErreichbar("Kein Mailversand eingerichtet: SMTP_HOST oder BREVO_SECRET fehlt in der .env.")

    # Markup ist unser eigenes HTML. In Jinja-Vorlagen wird alles andere automatisch
    # escaped, Brevo macht das ebenso, außer die Vorlage verwendet |safe.
    params = {
        "title": subject,
        "name": recipient_name,
        "email": recipient_mail,
        "amount": amount,
        "message": Markup(str(escape(message)).replace("\n", "<br>")),
        "verbrauch": Markup(verbrauch or ""),
        "gutschrift": gutschrift or "€ 0,00",
        "abbuchung": abbuchung or "€ 0,00",
        "qr": "",
        # Bilder im Text kennt die Brevo-API nicht
        "logo": bool(config.SMTP_HOST) and vorlagen.LOGO.is_file(),
    }
    if qr_png:
        # Bei der Brevo-API hängt der Code als Datei an
        code = Markup('<img src="cid:qr" alt="QR-Code" width="240">') if config.SMTP_HOST else "Der QR-Code ist im Anhang."
        params["qr"] = Markup("Überweise mit deiner Banking-App:<br>{}<br>{}").format(code, qr_text)
    try:
        art, ziel = vorlagen.zerlegen(vorlage_waehlen(template))
        html = vorlagen.rendern(ziel, params) if art == "jinja" else None
    except Exception as e:  # Datei fehlt oder Fehler in der Vorlage: es ging sicher nichts raus
        raise MailAbgelehnt(f"Vorlage {template}: {e}") from e

    if config.SMTP_HOST:
        bilder = {"qr": qr_png} if qr_png else {}
        if params["logo"] and "cid:logo" in html:
            bilder["logo"] = vorlagen.LOGO.read_bytes()
        smtp_senden(subject, recipient_mail, recipient_name, message, html, bilder)
        return
    inhalt = {"htmlContent": html} if html is not None else {"templateId": ziel, "params": params}
    if qr_png:
        inhalt["attachment"] = [{"name": "ueberweisung.png", "content": base64.b64encode(qr_png).decode()}]
    brevo_senden(subject, recipient_mail, recipient_name, inhalt)


def _zustellen(mail):
    """Sendet eine Mail und trägt das Ergebnis ein. Gibt False zurück, wenn der Mailserver fehlt."""
    daten = json.loads(mail.daten)
    try:
        qr = daten.get("qr")
        qr_png, qr_text = fuer_mail(db.session.get(Mitglied, qr["mitglied_id"]), qr["betrag"]) if qr else (None, None)
        single_mail(
            subject=mail.betreff,
            recipient_mail=mail.empfaenger,
            recipient_name=mail.empfaenger_name,
            message=daten["nachricht"],
            amount=daten["guthaben"],
            verbrauch=daten.get("verbrauch"),
            gutschrift=daten.get("gutschrift"),
            abbuchung=daten.get("abbuchung"),
            template=daten["vorlage"],
            qr_png=qr_png,
            qr_text=qr_text,
        )
    except NichtErreichbar as e:
        mail.status, mail.fehler = "offen", str(e)
        return False
    except SpaeterNochmal as e:
        mail.status, mail.fehler = "offen", str(e)
    except MailAbgelehnt as e:
        mail.status, mail.fehler = "fehler", str(e)
    except Exception as e:
        mail.status, mail.fehler = "unklar", f"Ungewiss, ob angekommen: {e}"
    else:
        mail.status, mail.fehler, mail.gesendet_am = "gesendet", None, utcnow()
    return True


def _aufraeumen():
    """Reste eines abgebrochenen Laufs, verfallene Mails und alte Personendaten."""
    liegen_geblieben = Mail.query.filter(or_(
        # Es läuft immer nur ein Scheduler: Was hier noch "laeuft", gehört zu keinem Versand mehr
        Mail.status == "laeuft",
        and_(Mail.status == "offen", Mail.erstellt_am < utcnow() - MAX_ALTER),
    )).all()
    for mail in liegen_geblieben:
        if mail.status == "laeuft":
            mail.status, mail.fehler = "unklar", "Versand abgebrochen, ungewiss ob angekommen."
        else:
            mail.status, mail.fehler = "verworfen", "Nach 24 Stunden nicht gesendet, verworfen."

    for mail in Mail.query.filter(Mail.daten.isnot(None), Mail.erstellt_am < utcnow() - AUFBEWAHRUNG):
        mail.empfaenger = mail.empfaenger_name = mail.daten = None
        mail.fehler = re.sub(r"\S+@\S+", "[Adresse entfernt]", mail.fehler) if mail.fehler else None
    db.session.commit()
    return liegen_geblieben


def _fehler_melden(mails):
    """Schreibt den Admins, wenn eine Aussendung abgeschlossen ist und Fehler hatte.

    mails: alle Mails, die dieser Lauf abgeschlossen hat. Nur Aussendungen lösen
    eine Meldung aus, eine fehlgeschlagene Admin-Mail also nie die nächste.
    """
    versaende = {(m.erstellt_am, m.betreff): m for m in mails if m.art == "aussendung"}
    for mail in versaende.values():
        status = Counter(m.status for m in versand_von(mail))
        fehler = status["fehler"] + status["unklar"] + status["verworfen"]
        if not fehler or status["offen"]:
            continue
        nachricht = (
            f"Die Aussendung \"{mail.betreff}\" vom {mail.erstellt_am.astimezone(LOCAL_TZ):%d.%m.%Y %H:%M} "
            f"ist nicht überall angekommen.\n\n"
            f"Gesendet: {status['gesendet']}\nFehlgeschlagen: {status['fehler'] + status['verworfen']}\n"
            f"Unklar: {status['unklar']}\nOhne E-Mail-Adresse: {status['ohne_adresse']}\n\n"
            f"Details stehen im Adminpanel unter Aussendungen, Versandprotokoll."
        )
        jetzt = utcnow()
        for adresse in einstellung("ADMIN_ADRESSEN"):
            einreihen("admin", adresse, "Admin", f"Aussendung fehlgeschlagen: {mail.betreff}", {
                "nachricht": nachricht, "vorlage": "jinja:aussendung_fehlgeschlagen.html", "guthaben": None,
            }, erstellt_am=jetzt)
    db.session.commit()


def einreihen_fehlgeschlagen(aussendung, fehler):
    """Die Aussendung kam gar nicht in die Warteschlange: im Protokoll zeigen und den Admins melden."""
    mail = Mail(
        art="aussendung", erstellt_am=utcnow(), status="fehler", betreff=aussendung.subject,
        daten=json.dumps({"nachricht": aussendung.message, "vorlage": ""}, ensure_ascii=False),
        fehler=f"Versand nicht gestartet, bitte prüfen und von Hand senden: {str(fehler)[:300]}",
    )
    db.session.add(mail)
    _fehler_melden([mail])


def senden():
    """Sendet die offenen Mails."""
    abgeschlossen = _aufraeumen()
    limit = einstellung("SMTP_MAILS_PRO_MINUTE") if config.SMTP_HOST else MAX_PRO_LAUF
    # Zuerst, was noch keinen Fehlversuch hat: Vorerst abgelehnte Mails halten sonst alle auf.
    # Benachrichtigungen warten nicht hinter einer großen Aussendung.
    ids = db.session.scalars(
        select(Mail.id).where(Mail.status == "offen")
        .order_by(Mail.fehler.isnot(None), Mail.art == "aussendung", Mail.id).limit(limit)
    ).all()
    for mail_id in ids:
        # Nur weiter, wenn die Mail noch offen ist, und das vor dem Senden speichern
        uebernommen = Mail.query.filter_by(id=mail_id, status="offen").update({"status": "laeuft"})
        db.session.commit()
        if not uebernommen:
            continue
        mail = db.session.get(Mail, mail_id)
        erreichbar = _zustellen(mail)
        if mail.status != "gesendet":
            logger.error("Mail #%d (%s): %s, %s", mail.id, mail.art, mail.status, mail.fehler)
        db.session.commit()
        if not erreichbar:
            break  # nächster Versuch beim nächsten Lauf
        abgeschlossen.append(mail)
    _fehler_melden(abgeschlossen)


# ---------------------------------------------------------------------------
# Protokoll
# ---------------------------------------------------------------------------

def protokoll(limit=100):
    """Die letzten Versände, je eine Zeile mit den Anzahlen, und {id: Vorlage}.

    limit gilt getrennt: Viele Benachrichtigungen verdrängen sonst die Aussendungen.
    """
    def anzahl(*status):
        return func.sum(case((Mail.status.in_(status), 1), else_=0))

    abfrage = (
        select(
            func.min(Mail.id).label("id"), Mail.art, Mail.erstellt_am, Mail.betreff,
            func.count().label("empfaenger"),
            anzahl("gesendet").label("gesendet"),
            anzahl("offen", "laeuft").label("offen"),
            anzahl("fehler", "unklar", "verworfen").label("fehler"),
            anzahl("ohne_adresse").label("ohne_adresse"),
        )
        .group_by(Mail.art, Mail.erstellt_am, Mail.betreff)
        .order_by(func.min(Mail.id).desc())
        .limit(limit)
    )
    versaende = [
        *db.session.execute(abfrage.where(Mail.art == "aussendung")),
        *db.session.execute(abfrage.where(Mail.art != "aussendung")),
    ]
    versaende.sort(key=lambda v: v.id, reverse=True)
    erste = Mail.query.filter(Mail.id.in_([v.id for v in versaende]), Mail.daten.isnot(None))
    return versaende, {m.id: vorlagen.bezeichnung(json.loads(m.daten)["vorlage"]) for m in erste}


def versand_von(mail):
    """Alle Mails aus demselben Versand."""
    return Mail.query.filter_by(
        art=mail.art, erstellt_am=mail.erstellt_am, betreff=mail.betreff
    ).order_by(Mail.id).all()


# Cronjob (wird von app.py gestartet)
def cronjob(app):
    with app.app_context():
        senden()
