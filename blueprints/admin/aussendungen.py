from flask import Blueprint, current_app, render_template, request, jsonify
from flask_login import login_required
from datetime import timedelta
from threading import Thread

from models import db, Mitglied, Buchung, Aussendung
from utils.brevo import (
    aussendungen as brevo_send,
    bulk_mail,
    single_mail,
    get_member_count,
)
from utils.einstellungen import einstellung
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


def _formularwert(zeitpunkt):
    """Ortszeit im Format von <input type="datetime-local">."""
    return zeitpunkt.astimezone(LOCAL_TZ).strftime("%Y-%m-%dT%H:%M") if zeitpunkt else ""


def _gespeicherte_senden(app, aussendung_id):
    with app.app_context():
        brevo_send(db.session.get(Aussendung, aussendung_id))


def _im_hintergrund_senden(app, mitglied_ids, subject, message, since, template):
    with app.app_context():
        mitglieder = Mitglied.query.filter(Mitglied.id.in_(mitglied_ids)).all()
        sent, failed = bulk_mail(mitglieder, subject, message, since=since, template=template)
        app.logger.info("Aussendung '%s': %d gesendet, %d fehlgeschlagen", subject, sent, failed)


# Uebersicht
@aussendungen_bp.route("/", methods=["GET"])
@login_required
def index():
    alle = Aussendung.query.order_by(Aussendung.id.desc()).all()
    return render_template(
        "admin/aussendungen.html",
        aussendungen=alle,
        brevo_template_default=einstellung("BREVO_TEMPLATE"),
        rhythmus_text=rhythmus_text,
        wochentage=WOCHENTAGE,
        max_tage=MAX_TAGE,
        erster_termin=_formularwert(erster_termin("7", utcnow())),
    )


# Sofortversand (Formular)
@aussendungen_bp.route("/send", methods=["POST"])
@login_required
def send_aussendung():
    data = request.get_json()
    subject = (data.get("subject") or "").strip()
    message = (data.get("message") or "").strip()
    days = int(data.get("days") or 7)
    alle_mitglieder = bool(data.get("alle_mitglieder", False))
    test_receiver = (data.get("test_receiver") or "").strip()
    brevo_tpl = data.get("brevo_template") or None
    if brevo_tpl:
        brevo_tpl = int(brevo_tpl)

    if not subject or not message:
        return jsonify({"success": False, "message": "Betreff und Nachricht sind erforderlich."})

    if test_receiver:
        response = single_mail(
            subject=subject,
            recipient_mail=test_receiver,
            recipient_name="Test User",
            message=message,
            amount="0.00 EUR",
            template=brevo_tpl,
        )
        if response.ok:
            return jsonify({"success": True, "message": f"Test-Email erfolgreich an {test_receiver} gesendet."})
        return jsonify({"success": False, "message": f"Fehler beim Senden: {response.status_code}"})

    if alle_mitglieder:
        mitglieder = Mitglied.query.filter_by(aktiv=True).all()
    else:
        since = utcnow() - timedelta(days=days)
        mitglieder = (
            db.session.query(Mitglied)
            .join(Buchung, Buchung.mitglied_id == Mitglied.id)
            .filter(
                Buchung.zeitstempel >= since,
                Buchung.storno == False,
                Mitglied.aktiv == True,
            )
            .distinct()
            .all()
        )

    if not mitglieder:
        return jsonify({"success": False, "message": "Keine Mitglieder gefunden."})

    # since nur setzen wenn nach Konsumenten gefiltert wird
    since = (utcnow() - timedelta(days=days)) if not alle_mitglieder else None
    # Im Hintergrund: Gunicorn bricht Requests nach 30 s ab, das reicht nicht für alle Mitglieder
    Thread(
        target=_im_hintergrund_senden,
        args=(current_app._get_current_object(), [m.id for m in mitglieder], subject, message, since, brevo_tpl),
        daemon=True,
    ).start()
    anzahl = sum(1 for m in mitglieder if m.email)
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

    a.subject = subject
    a.message = message
    a.frequenz = frequenz
    a.next_run = next_run
    a.alle_mitglieder = bool(data.get("alle_mitglieder", False))

    interval = intervall_tage(frequenz)
    days = int(data.get("days") or interval)
    if not a.alle_mitglieder and days < interval:
        days = interval
    a.member_days = days

    brevo_tpl = data.get("brevo_template") or None
    a.brevo_template = int(brevo_tpl) if brevo_tpl else None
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
    count = get_member_count(a)
    return jsonify({"success": True, "count": count})


# Sofortversand einer gespeicherten Aussendung
@aussendungen_bp.route("/run/<int:id>", methods=["POST"])
@login_required
def run_aussendung(id):
    a = Aussendung.query.get_or_404(id)
    if not a.aktiv:
        return jsonify({"success": False, "message": "Aussendung ist inaktiv."})
    # Im Hintergrund: Gunicorn bricht Requests nach 30 s ab. Der geplante Termin bleibt.
    Thread(target=_gespeicherte_senden, args=(current_app._get_current_object(), a.id), daemon=True).start()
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
            "brevo_template": a.brevo_template,
            "aktiv": a.aktiv,
        },
    })


# Empfaenger-Anzahl fuer Ad-hoc-Versand (Formular-Vorschau)
@aussendungen_bp.route("/send_preview", methods=["POST"])
@login_required
def send_preview():
    data = request.get_json()
    alle = bool(data.get("alle_mitglieder", False))
    days = int(data.get("days") or 7)

    if alle:
        count = Mitglied.query.filter_by(aktiv=True).count()
    else:
        since = utcnow() - timedelta(days=days)
        count = (
            db.session.query(Mitglied.id)
            .join(Buchung, Buchung.mitglied_id == Mitglied.id)
            .filter(
                Buchung.zeitstempel >= since,
                Buchung.storno == False,
                Mitglied.aktiv == True,
            )
            .distinct()
            .count()
        )
    return jsonify({"success": True, "count": count})


# Cronjob (wird von app.py gestartet)
def cronjob(app):
    with app.app_context():
        for a in Aussendung.query.filter_by(aktiv=True).all():
            try:
                if a.next_run is None:  # kein Termin, z. B. nach einem Import: nie sofort senden
                    a.next_run = erster_termin(a.frequenz, utcnow())
                    db.session.commit()
                elif a.next_run <= utcnow():
                    # brevo_send speichert den neuen Termin vor dem Versand mit
                    a.next_run = naechster_termin(a.frequenz, a.next_run, utcnow())
                    brevo_send(a)
            except Exception:
                # Eine kaputte Aussendung darf die anderen nicht aufhalten
                db.session.rollback()
                current_app.logger.exception("Aussendung #%s fehlgeschlagen", a.id)
