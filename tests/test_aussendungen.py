"""Tests for sending Aussendungen: gunicorn kills requests after 30 s."""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from blueprints.admin.aussendungen import cronjob
from models import Aussendung, Mail, Mitglied
from utils.brevo import MailAbgelehnt
from utils.einstellungen import speichern
from utils.zeit import LOCAL_TZ, utcnow


def _aussendung(db, **kwargs):
    a = Aussendung(subject="S", message="M", frequenz="7", alle_mitglieder=True, aktiv=True, **kwargs)
    db.session.add(a)
    db.session.commit()
    return a


def test_run_sendet_ohne_den_termin_zu_verschieben(auth_client, db):
    db.session.add(Mitglied(name="A", email="a@example.com", aktiv=True, guthaben=0))
    termin = utcnow() + timedelta(days=3)
    a = _aussendung(db, next_run=termin)

    data = auth_client.post(f"/admin/aussendungen/run/{a.id}").get_json()

    assert data["success"] is True
    assert Mail.query.one().status == "offen"
    a = db.session.get(Aussendung, a.id)
    assert a.next_run == termin
    assert a.last_run is not None


def test_scheduler_sendet_einmal_und_plant_weiter(app, db):
    db.session.add(Mitglied(name="A", email="a@example.com", aktiv=True, guthaben=0))
    a = _aussendung(db, next_run=utcnow() - timedelta(days=15))

    cronjob(app)
    cronjob(app)

    assert Mail.query.count() == 1
    db.session.refresh(a)
    assert a.next_run > utcnow()
    assert a.last_run is not None


def test_ohne_termin_wird_nur_geplant(app, db):
    """Nach dem Import eines alten Backups darf nichts sofort rausgehen."""
    a = _aussendung(db)
    cronjob(app)

    assert Mail.query.count() == 0
    db.session.refresh(a)
    assert a.next_run > utcnow()


def test_fehler_beim_einreihen_wird_einmal_gemeldet(app, db):
    speichern({"ADMIN_ADRESSEN": "admin@example.com"}, "test")
    a = _aussendung(db, next_run=utcnow() - timedelta(minutes=1))
    with patch("blueprints.admin.aussendungen.aussendung_einreihen", side_effect=RuntimeError("kaputt")):
        cronjob(app)
        cronjob(app)

    assert [(m.art, m.status) for m in Mail.query.order_by(Mail.id)] == [("aussendung", "fehler"), ("admin", "offen")]
    assert "kaputt" in Mail.query.filter_by(art="aussendung").one().fehler
    assert db.session.get(Aussendung, a.id).next_run > utcnow()


def test_fehler_bei_einer_aussendung_haelt_die_naechste_nicht_auf(app, db, caplog):
    for _ in range(2):
        _aussendung(db, next_run=utcnow() - timedelta(minutes=1))
    with patch("blueprints.admin.aussendungen.aussendung_einreihen", side_effect=[RuntimeError("kaputt"), None]) as send:
        cronjob(app)

    assert send.call_count == 2
    assert "kaputt" in caplog.text


def test_aktivieren_holt_verpasste_termine_nicht_nach(auth_client, db):
    a = _aussendung(db, next_run=utcnow() - timedelta(days=1))
    a.aktiv = False
    db.session.commit()

    auth_client.post(f"/admin/aussendungen/toggle/{a.id}")

    db.session.refresh(a)
    assert a.aktiv is True
    assert a.next_run > utcnow()


def _speichern(client, **werte):
    daten = {"subject": "S", "message": "M", "frequenz": "7", "alle_mitglieder": True}
    return client.post("/admin/aussendungen/create", json={**daten, **werte}).get_json()


def test_formular_speichert_termin_in_ortszeit(auth_client, db):
    assert _speichern(auth_client, frequenz="monat:31", next_run="2099-07-31T18:30")["success"] is True

    a = Aussendung.query.one()
    assert a.next_run == datetime(2099, 7, 31, 18, 30, tzinfo=LOCAL_TZ)
    geladen = auth_client.get(f"/admin/aussendungen/get/{a.id}").get_json()["aussendung"]
    assert (geladen["rhythmus"], geladen["rhythmus_zahl"]) == ("monat", 31)
    assert geladen["next_run"] == "2099-07-31T18:30"
    assert "monatlich am 31." in auth_client.get("/admin/aussendungen/").get_data(as_text=True)


@pytest.mark.parametrize("werte", [
    {"frequenz": "0"}, {"frequenz": "-3"}, {"frequenz": "abc"},
    {"next_run": "2020-01-01T10:00"}, {"next_run": "morgen"}, {"subject": " "},
])
def test_formular_lehnt_ungueltiges_ab(auth_client, db, werte):
    antwort = _speichern(auth_client, **werte)
    assert antwort["success"] is False
    assert antwort["message"]
    assert Aussendung.query.count() == 0


def test_bearbeiten_mit_fehler_aendert_nichts(auth_client, db):
    a = _aussendung(db, next_run=utcnow() + timedelta(days=1))
    antwort = auth_client.post(f"/admin/aussendungen/update/{a.id}", json={"subject": "", "message": "M"}).get_json()
    assert antwort["success"] is False
    db.session.refresh(a)
    assert a.subject == "S"


def test_run_refuses_inactive(auth_client, db):
    a = _aussendung(db)
    a.aktiv = False
    db.session.commit()

    assert auth_client.post(f"/admin/aussendungen/run/{a.id}").get_json()["success"] is False


def _mitglieder(db):
    db.session.add_all([
        Mitglied(name="Mit Adresse", email="a@example.com", aktiv=True, guthaben=-250),
        Mitglied(name="Ohne", aktiv=True, guthaben=0),
        Mitglied(name="Leer", email="", aktiv=True, guthaben=0),
        Mitglied(name="Inaktiv", email="i@example.com", aktiv=False, guthaben=0),
    ])
    db.session.commit()


def test_formular_reiht_nur_ein(auth_client, db):
    """Der Request sendet nicht selbst: Gunicorn bricht ihn nach 30 s ab."""
    _mitglieder(db)
    with patch("utils.brevo.requests.post") as post:
        data = auth_client.post(
            "/admin/aussendungen/send",
            json={"subject": "S", "message": "M", "alle_mitglieder": True},
        ).get_json()

    post.assert_not_called()
    assert data["message"].startswith("Versand an 1 Mitglieder")
    assert {(m.empfaenger_name, m.status) for m in Mail.query} == {
        ("Mit Adresse", "offen"), ("Ohne", "ohne_adresse"), ("Leer", "ohne_adresse"),
    }


def test_vorschau_zaehlt_nur_mitglieder_mit_adresse(auth_client, db):
    _mitglieder(db)
    a = _aussendung(db)
    assert auth_client.get(f"/admin/aussendungen/preview/{a.id}").get_json()["count"] == 1
    formular = auth_client.post("/admin/aussendungen/send_preview", json={"alle_mitglieder": True})
    assert formular.get_json()["count"] == 1


def test_testmail_meldet_den_fehler(auth_client, db):
    with patch("blueprints.admin.aussendungen.single_mail", side_effect=MailAbgelehnt("Brevo 401: nein")):
        data = auth_client.post("/admin/aussendungen/send", json={
            "subject": "S", "message": "M", "test_receiver": "t@example.com",
        }).get_json()

    assert data == {"success": False, "message": "Fehler beim Senden: Brevo 401: nein"}
    assert Mail.query.count() == 0


def test_erinnerung_an_geschwaerzte_mitglieder(auth_client, db):
    db.session.add_all([
        Mitglied(name="Schwarz", email="s@example.com", aktiv=True, guthaben=-500, blacklist=True),
        Mitglied(name="Frei", email="f@example.com", aktiv=True, guthaben=500),
    ])
    db.session.commit()

    formular = {"alle_mitglieder": False, "days": 0}
    assert auth_client.post("/admin/aussendungen/send_preview", json=formular).get_json()["count"] == 1
    assert _speichern(auth_client, frequenz="monat:30", **formular)["success"] is True
    assert "Geschwärzte Mitglieder" in auth_client.get("/admin/aussendungen/").get_data(as_text=True)

    a = Aussendung.query.one()
    assert a.member_days == 0
    auth_client.post(f"/admin/aussendungen/run/{a.id}")
    assert [m.empfaenger_name for m in Mail.query] == ["Schwarz"]


def test_konsumenten_mindestens_ein_intervall(auth_client, db):
    _speichern(auth_client, frequenz="14", alle_mitglieder=False, days=3)
    _speichern(auth_client, frequenz="14", alle_mitglieder=False, days="")
    assert [a.member_days for a in Aussendung.query] == [14, 14]
