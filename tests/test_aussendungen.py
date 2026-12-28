"""Tests for sending Aussendungen: gunicorn kills requests after 30 s."""
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from blueprints.admin.aussendungen import cronjob
from models import Aussendung, Mitglied
from utils.brevo import aussendungen, single_mail
from utils.zeit import LOCAL_TZ, utcnow


def _aussendung(db, **kwargs):
    a = Aussendung(subject="S", message="M", frequenz="7", alle_mitglieder=True, aktiv=True, **kwargs)
    db.session.add(a)
    db.session.commit()
    return a


class SyncThread:
    """Runs the target on start(), so the test can see the result."""

    def __init__(self, target, args, daemon):
        self.target, self.args = target, args
        assert daemon

    def start(self):
        self.target(*self.args)


def test_brevo_call_has_a_timeout(app):
    with patch("utils.brevo.requests.post") as post:
        single_mail("s", "a@example.com", "A", "m", "0")
    assert post.call_args.kwargs["timeout"] == 10


def test_run_sendet_ohne_den_termin_zu_verschieben(auth_client, db):
    termin = utcnow() + timedelta(days=3)
    a = _aussendung(db, next_run=termin)

    with patch("blueprints.admin.aussendungen.Thread", SyncThread), \
            patch("blueprints.admin.aussendungen.brevo_send") as send:
        data = auth_client.post(f"/admin/aussendungen/run/{a.id}").get_json()

    assert data["success"] is True
    send.assert_called_once()
    assert db.session.get(Aussendung, a.id).next_run == termin


def test_scheduler_sendet_einmal_und_plant_weiter(app, db):
    termin = utcnow() - timedelta(days=15)
    a = _aussendung(db, next_run=termin)

    with patch("utils.brevo.bulk_mail", return_value=(1, 0)) as bulk:
        cronjob(app)
        cronjob(app)

    bulk.assert_called_once()
    db.session.refresh(a)
    assert a.next_run > utcnow()
    assert a.last_run is not None


def test_ohne_termin_wird_nur_geplant(app, db):
    """Nach dem Import eines alten Backups darf nichts sofort rausgehen."""
    a = _aussendung(db)
    with patch("blueprints.admin.aussendungen.brevo_send") as send:
        cronjob(app)

    send.assert_not_called()
    db.session.refresh(a)
    assert a.next_run > utcnow()


def test_fehler_bei_einer_aussendung_haelt_die_naechste_nicht_auf(app, db, caplog):
    for _ in range(2):
        _aussendung(db, next_run=utcnow() - timedelta(minutes=1))
    with patch("blueprints.admin.aussendungen.brevo_send", side_effect=[RuntimeError("kaputt"), None]) as send:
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


def test_last_run_is_saved_before_sending(app, db):
    """If the process dies mid-send, nobody gets the same mail twice."""
    a = _aussendung(db)
    gesehen = []

    def bulk(*args, **kwargs):
        db.session.expire_all()
        gesehen.append(db.session.get(Aussendung, a.id).last_run)
        return 0, 0

    with patch("utils.brevo.bulk_mail", side_effect=bulk):
        aussendungen(a)

    assert gesehen[0] is not None


def test_form_send_returns_before_mails_go_out(auth_client, db):
    db.session.add(Mitglied(name="A", email="a@example.com", aktiv=True, guthaben=0))
    db.session.commit()
    thread = MagicMock()

    with patch("blueprints.admin.aussendungen.Thread", return_value=thread), \
            patch("blueprints.admin.aussendungen.bulk_mail") as bulk:
        data = auth_client.post(
            "/admin/aussendungen/send",
            json={"subject": "S", "message": "M", "alle_mitglieder": True},
        ).get_json()

    assert data["success"] is True
    thread.start.assert_called_once()
    bulk.assert_not_called()


def test_background_send_reaches_members(auth_client, db):
    db.session.add(Mitglied(name="A", email="a@example.com", aktiv=True, guthaben=0))
    db.session.commit()

    with patch("blueprints.admin.aussendungen.Thread", SyncThread), \
            patch("blueprints.admin.aussendungen.bulk_mail", return_value=(1, 0)) as bulk:
        auth_client.post(
            "/admin/aussendungen/send",
            json={"subject": "S", "message": "M", "alle_mitglieder": True},
        )

    assert [m.name for m in bulk.call_args.args[0]] == ["A"]
