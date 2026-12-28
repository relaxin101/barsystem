import json

import requests
from flask import Blueprint, current_app, render_template, request, jsonify
from flask_login import login_required

import config
from models import db, Aussendung, Mail
from utils import vorlagen
from utils.brevo import brevo_vorlagen
from utils.mails import (
    anzahl_mit_adresse,
    aussendung_einreihen,
    einreihen_fehlgeschlagen,
    protokoll,
    single_mail,
    versand_einreihen,
    versand_von,
    vorlage_von,
)
from utils.rhythmus import (
    MAX_TAGE,
    WOCHENTAGE,
    erster_termin,
    intervall_tage,
    naechster_termin,
    rhythmus_text,
    zerlegen,
    zerlegen_oder_woechentlich,
)
from utils.zeit import LOCAL_TZ, parse_local, utcnow

aussendungen_bp = Blueprint("aussendungen", __name__, url_prefix="/aussendungen")

ARTEN = {
    "aussendung": "Aussendung",
    "schwaerzung": "Schwärzung",
    "aufbuchung": "Aufbuchung",
    "admin": "Admin",
}
STATUS = {
    "offen": "wartet",
    "laeuft": "wird gesendet",
    "gesendet": "gesendet",
    "fehler": "fehlgeschlagen",
    "unklar": "unklar",
    "ohne_adresse": "keine E-Mail-Adresse",
    "verworfen": "verworfen",
}


def _tage(data, minimum):
    """Zeitraum für die Konsumenten. 0 steht für die geschwärzten Mitglieder."""
    wert = data.get("days")
    tage = minimum if wert in (None, "") else int(wert)
    return tage if tage == 0 else max(tage, minimum)


def _formularwert(zeitpunkt):
    """Ortszeit im Format von <input type="datetime-local">."""
    return zeitpunkt.astimezone(LOCAL_TZ).strftime("%Y-%m-%dT%H:%M") if zeitpunkt else ""


# Uebersicht
@aussendungen_bp.route("/", methods=["GET"])
@login_required
def index():
    alle = Aussendung.query.order_by(Aussendung.id.desc()).all()
    versaende, verwendete_vorlagen = protokoll()
    return render_template(
        "admin/aussendungen.html",
        aussendungen=alle,
        protokoll=versaende,
        verwendete_vorlagen=verwendete_vorlagen,
        arten=ARTEN,
        rhythmus_text=rhythmus_text,
        wochentage=WOCHENTAGE,
        max_tage=MAX_TAGE,
        erster_termin=_formularwert(erster_termin("7", utcnow())),
    )


# Ein Versand aus dem Protokoll
@aussendungen_bp.route("/protokoll/<int:mail_id>", methods=["GET"])
@login_required
def versand_details(mail_id):
    mail = Mail.query.get_or_404(mail_id)
    daten = json.loads(mail.daten) if mail.daten else {}
    return render_template(
        "admin/versand.html",
        mail=mail,
        nachricht=daten.get("nachricht"),
        vorlage=vorlagen.bezeichnung(daten.get("vorlage")),
        mails=versand_von(mail),
        arten=ARTEN,
        status=STATUS,
    )


# Auswahl für static/js/vorlagen.js
@aussendungen_bp.route("/vorlagen", methods=["GET"])
@login_required
def vorlagen_liste():
    def eintrag(wert, name):
        return {"wert": wert, "name": name}

    gruppen = {"Jinja (static/mail)": [
        eintrag(f"jinja:{datei}", f"[Jinja] {datei}") for datei in vorlagen.jinja_dateien()
    ]}
    hinweis = None
    if config.SMTP_HOST:
        hinweis = "Brevo-Vorlagen gibt es bei SMTP nicht."
    elif config.BREVO_SECRET:
        try:
            gruppen["Brevo"] = [
                eintrag(f"brevo:{id}", f"[Brevo] {name} (ID {id})") for id, name in brevo_vorlagen()
            ]
        except (requests.RequestException, ValueError) as e:
            current_app.logger.warning("Brevo-Vorlagen nicht geladen: %s", e)
            hinweis = "Brevo-Vorlagen konnten nicht geladen werden."
    return jsonify({"gruppen": gruppen, "hinweis": hinweis})


# Sofortversand (Formular)
@aussendungen_bp.route("/send", methods=["POST"])
@login_required
def send_aussendung():
    data = request.get_json()
    subject = (data.get("subject") or "").strip()
    message = (data.get("message") or "").strip()
    days = _tage(data, 1)
    alle_mitglieder = bool(data.get("alle_mitglieder", False))
    test_receiver = (data.get("test_receiver") or "").strip()
    vorlage = data.get("vorlage") or ""

    if not subject or not message:
        return jsonify({"success": False, "message": "Betreff und Nachricht sind erforderlich."})

    if test_receiver:
        try:
            single_mail(
                subject=subject,
                recipient_mail=test_receiver,
                recipient_name="Test User",
                message=message,
                amount="0.00 EUR",
                template=vorlage,
            )
        except Exception as e:
            current_app.logger.warning("Test-Email fehlgeschlagen: %s", e)
            return jsonify({"success": False, "message": f"Fehler beim Senden: {e}"})
        return jsonify({"success": True, "message": f"Test-Email erfolgreich an {test_receiver} gesendet."})

    anzahl = anzahl_mit_adresse(alle_mitglieder, days)
    if not anzahl:
        return jsonify({"success": False, "message": "Keine Mitglieder mit E-Mail-Adresse gefunden."})

    versand_einreihen(subject, message, alle_mitglieder, days, vorlage)
    db.session.commit()
    return jsonify({"success": True, "message": f"Versand an {anzahl} Mitglieder gestartet."})


def _formular_uebernehmen(a, data):
    """Prüft die Formularwerte und schreibt sie in a. Gibt einen Fehlertext zurück oder None."""
    subject = (data.get("subject") or "").strip()
    message = (data.get("message") or "").strip()
    if not subject or not message:
        return "Betreff und Nachricht sind erforderlich."

    frequenz = str(data.get("frequenz") or "7").strip()
    try:
        zerlegen(frequenz)
    except ValueError:
        return f"Ungültiger Rhythmus. Erlaubt sind 1 bis {MAX_TAGE} Tage, ein Wochentag oder ein Tag im Monat."

    try:
        next_run = parse_local(data["next_run"]) if data.get("next_run") else erster_termin(frequenz, utcnow())
    except ValueError:
        return "Ungültiges Datum beim nächsten Versand."
    if next_run <= utcnow():
        return "Der nächste Versand muss in der Zukunft liegen."

    try:
        vorlage_art, vorlage = vorlagen.zerlegen(data.get("vorlage"))
    except ValueError as e:
        return str(e)

    a.subject = subject
    a.message = message
    a.frequenz = frequenz
    a.next_run = next_run
    a.alle_mitglieder = bool(data.get("alle_mitglieder", False))
    a.member_days = _tage(data, intervall_tage(frequenz))

    a.mail_vorlage = vorlage if vorlage_art == "jinja" else None
    a.brevo_template = vorlage if vorlage_art == "brevo" else None
    return None


# Neue Aussendung speichern
@aussendungen_bp.route("/create", methods=["POST"])
@login_required
def create_aussendung():
    a = Aussendung(aktiv=True)
    fehler = _formular_uebernehmen(a, request.get_json())
    if fehler:
        return jsonify({"success": False, "message": fehler})
    db.session.add(a)
    db.session.commit()
    return jsonify({"success": True})


# Aussendung aktualisieren
@aussendungen_bp.route("/update/<int:id>", methods=["POST"])
@login_required
def update_aussendung(id):
    a = Aussendung.query.get_or_404(id)
    fehler = _formular_uebernehmen(a, request.get_json())
    if fehler:
        return jsonify({"success": False, "message": fehler})
    db.session.commit()
    return jsonify({"success": True})


# Vorschlag für "Nächster Versand", wenn im Formular der Rhythmus wechselt
@aussendungen_bp.route("/termin", methods=["GET"])
@login_required
def termin_vorschlag():
    termin = erster_termin(request.args.get("frequenz", "7"), utcnow())
    return jsonify({"success": True, "next_run": _formularwert(termin)})


# Aussendung loeschen
@aussendungen_bp.route("/delete/<int:id>", methods=["POST"])
@login_required
def delete_aussendung(id):
    a = Aussendung.query.get_or_404(id)
    db.session.delete(a)
    db.session.commit()
    return jsonify({"success": True})


# Aktiv-Toggle
@aussendungen_bp.route("/toggle/<int:id>", methods=["POST"])
@login_required
def toggle_aussendung(id):
    a = Aussendung.query.get_or_404(id)
    a.aktiv = not a.aktiv
    # Während der Pause verpasste Termine nicht nachholen
    if a.aktiv and a.next_run and a.next_run <= utcnow():
        a.next_run = naechster_termin(a.frequenz, a.next_run, utcnow())
    db.session.commit()
    termin = a.next_run.astimezone(LOCAL_TZ).strftime("%d.%m.%Y %H:%M") if a.aktiv and a.next_run else "—"
    return jsonify({"success": True, "aktiv": a.aktiv, "next_run": termin})


# Empfaenger-Vorschau fuer gespeicherte Aussendung
@aussendungen_bp.route("/preview/<int:id>", methods=["GET"])
@login_required
def preview_aussendung(id):
    a = Aussendung.query.get_or_404(id)
    return jsonify({"success": True, "count": anzahl_mit_adresse(a.alle_mitglieder, a.member_days)})


# Sofortversand einer gespeicherten Aussendung
@aussendungen_bp.route("/run/<int:id>", methods=["POST"])
@login_required
def run_aussendung(id):
    a = Aussendung.query.get_or_404(id)
    if not a.aktiv:
        return jsonify({"success": False, "message": "Aussendung ist inaktiv."})
    # Der geplante Termin bleibt
    aussendung_einreihen(a)
    db.session.commit()
    return jsonify({"success": True, "message": "Versand gestartet."})


# Aussendung laden (fuer Bearbeitungs-Formular)
@aussendungen_bp.route("/get/<int:id>", methods=["GET"])
@login_required
def get_aussendung(id):
    a = Aussendung.query.get_or_404(id)
    rhythmus, rhythmus_zahl = zerlegen_oder_woechentlich(a.frequenz)
    return jsonify({
        "success": True,
        "aussendung": {
            "id": a.id,
            "subject": a.subject,
            "message": a.message,
            "rhythmus": rhythmus,
            "rhythmus_zahl": rhythmus_zahl,
            "next_run": _formularwert(a.next_run),
            "member_days": a.member_days,
            "alle_mitglieder": a.alle_mitglieder,
            "vorlage": vorlage_von(a),
            "aktiv": a.aktiv,
        },
    })


# Empfaenger-Anzahl fuer Ad-hoc-Versand (Formular-Vorschau)
@aussendungen_bp.route("/send_preview", methods=["POST"])
@login_required
def send_preview():
    data = request.get_json()
    alle = bool(data.get("alle_mitglieder", False))
    days = _tage(data, 1)

    return jsonify({"success": True, "count": anzahl_mit_adresse(alle, days)})


# Cronjob (wird von app.py gestartet)
def cronjob(app):
    with app.app_context():
        for a in Aussendung.query.filter_by(aktiv=True).all():
            try:
                if a.next_run is None:  # kein Termin, z. B. nach einem Import: nie sofort senden
                    a.next_run = erster_termin(a.frequenz, utcnow())
                elif a.next_run <= utcnow():
                    a.next_run = naechster_termin(a.frequenz, a.next_run, utcnow())
                    aussendung_einreihen(a)
                db.session.commit()
            except Exception as e:
                # Eine kaputte Aussendung darf die anderen nicht aufhalten. Sie wartet auf
                # den nächsten Termin, sonst käme die Meldung jede Minute.
                db.session.rollback()
                current_app.logger.exception("Aussendung #%s fehlgeschlagen", a.id)
                a.next_run = naechster_termin(a.frequenz, a.next_run or utcnow(), utcnow())
                einreihen_fehlgeschlagen(a, e)
