"""Mails bei Schwärzung und Aufbuchung."""
import json
import re
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

import pytest

from models import Buchung, Mail
from tests.conftest import make_excel
from utils.auto_aufbuchung import _handle_message
from utils.einstellungen import speichern
from utils.zeit import utcnow


@pytest.fixture(autouse=True)
def mails_an(app, monkeypatch):
    monkeypatch.setattr("config.SMTP_HOST", "smtp.example.org")
    speichern({"MAIL_BEI_SCHWAERZUNG": "1", "MAIL_BEI_AUFBUCHUNG": "1"}, "test")


@pytest.fixture()
def knapp(db, mitglied):
    """Der nächste Artikel (2 €) führt zur Schwärzung."""
    mitglied.email = "m@example.org"
    mitglied.guthaben = -900
    mitglied.schwaerzungs_grenze = -1000
    db.session.commit()
    return mitglied


def _mails():
    return [(m.art, json.loads(m.daten)) for m in Mail.query.order_by(Mail.id)]


def _kaufen(client, mitglied, artikel):
    return client.post("/bar/buchen", json={"mitglied_id": mitglied.id, "artikel_id": artikel.id, "menge": 1})


def _aufbuchen(client, mitglied, betrag):
    return client.post(f"/admin/guthaben/aufbuchung/{mitglied.id}", json={"betrag": betrag, "beschreibung": "Test"})


def test_kauf_meldet_die_schwaerzung_genau_einmal(client, db, knapp, artikel):
    assert _kaufen(client, knapp, artikel).status_code == 200
    assert _kaufen(client, knapp, artikel).status_code == 400

    (art, daten), = _mails()
    assert art == "schwaerzung"
    assert daten["guthaben"] == "€ -11,00"
    assert daten["vorlage"] == "jinja:schwaerzung.html"


def test_buchung_wartet_nicht_auf_den_mailserver(client, db, knapp, artikel):
    with patch("utils.smtp.smtplib.SMTP") as smtp, patch("utils.brevo.requests.post") as post:
        _kaufen(client, knapp, artikel)
    smtp.assert_not_called()
    post.assert_not_called()


def test_kaputte_einstellung_verhindert_keine_buchung(auth_client, db, knapp, monkeypatch, caplog):
    monkeypatch.setenv("QR_AUFSCHLAG", "zehn")
    datei = make_excel([{"id": knapp.id, "betrag": -5}])
    auth_client.post("/admin/guthaben/guthaben_import", data={"file": (datei, "a.xlsx")})

    db.session.refresh(knapp)
    assert (knapp.guthaben, Buchung.query.count()) == (-1400, 1)
    assert _mails() == []
    assert "nicht erstellt" in caplog.text


def test_fehlgeschlagene_buchung_verschickt_nichts(client, db, knapp, artikel):
    with patch("blueprints.bar.db.session.commit", side_effect=RuntimeError):
        assert _kaufen(client, knapp, artikel).status_code == 500
    assert _mails() == []


@pytest.mark.parametrize("weg", ["von Hand", "Abzug", "Excel", "Storno einer Aufbuchung", "Storno zurück"])
def test_alle_wege_zur_schwaerzung(auth_client, db, knapp, weg):
    def buchung(betrag, storno):
        b = Buchung(mitglied_id=knapp.id, menge=1, preis_pro_einheit=betrag, gesamtpreis=betrag,
                    zeitstempel=utcnow(), storno=storno)
        db.session.add(b)
        db.session.commit()
        return b.id

    if weg == "von Hand":
        for _ in range(2):  # der zweite Aufruf ändert nichts mehr
            auth_client.post(f"/admin/guthaben/mitglied_blacklist_toggle/{knapp.id}", json={"blacklist": True})
    elif weg == "Abzug":
        _aufbuchen(auth_client, knapp, "-2")
    elif weg == "Excel":
        datei = make_excel([{"id": knapp.id, "betrag": -2}])
        auth_client.post("/admin/guthaben/guthaben_import", data={"file": (datei, "a.xlsx")})
    elif weg == "Storno einer Aufbuchung":
        auth_client.post(f"/admin/buchungen/toggle/{buchung(200, False)}")
    else:
        auth_client.post(f"/admin/buchungen/toggle/{buchung(-200, True)}")

    db.session.refresh(knapp)
    assert knapp.blacklist is True
    assert [art for art, _ in _mails()] == ["schwaerzung"]


@pytest.mark.parametrize("betrag, geschwaerzt, satz", [
    ("23.50", False, "Deine Schwärzung ist aufgehoben."),  # genau 0,00 reicht
    ("23.49", True, "Deine Schwärzung gilt noch"),
])
def test_aufbuchung_nennt_die_schwaerzung(auth_client, db, knapp, betrag, geschwaerzt, satz):
    knapp.guthaben, knapp.blacklist = -2350, True
    db.session.commit()

    _aufbuchen(auth_client, knapp, betrag)

    db.session.refresh(knapp)
    assert knapp.blacklist is geschwaerzt
    (art, daten), = _mails()
    assert art == "aufbuchung"
    assert daten["nachricht"].startswith(f"Dir wurden € {betrag.replace('.', ',')} aufgebucht.")
    assert satz in daten["nachricht"]


def test_aufbuchung_ohne_schwaerzung_erwaehnt_sie_nicht(auth_client, db, knapp):
    _aufbuchen(auth_client, knapp, "5")
    (_, daten), = _mails()
    assert daten["nachricht"] == "Dir wurden € 5,00 aufgebucht."
    assert daten["guthaben"] == "€ -4,00"


def test_auto_aufbuchung_bestaetigt(app, db, knapp):
    knapp.guthaben, knapp.blacklist = -500, True
    db.session.commit()
    speichern({"AUTO_SENDER": "bank@example.com"}, "test")
    bankmail = EmailMessage()
    bankmail["From"], bankmail["Subject"] = "bank@example.com", "Eingang"
    bankmail.set_content("Absender: Test Mitglied Betrag: 10,00")
    postfach = MagicMock()
    postfach.fetch.return_value = ("OK", [(None, bankmail.as_bytes())])

    with patch("utils.auto_aufbuchung.suche_mitglied", return_value=[knapp]):
        _handle_message(postfach, b"1", re.compile("Absender: (.+?) Betrag"), re.compile(r"Betrag: (\d+,\d+)"))

    (art, daten), = _mails()
    assert art == "aufbuchung"
    assert daten["nachricht"] == "Dir wurden € 10,00 aufgebucht.\nDeine Schwärzung ist aufgehoben."


def test_excel_import_bestaetigt_nichts(auth_client, db, knapp):
    datei = make_excel([{"id": knapp.id, "betrag": 5}])
    auth_client.post("/admin/guthaben/guthaben_import", data={"file": (datei, "a.xlsx")})
    db.session.refresh(knapp)
    assert knapp.guthaben == -400
    assert _mails() == []


@pytest.mark.parametrize("grund", ["ausgeschaltet", "keine Adresse", "kein Mailversand"])
def test_ohne_voraussetzung_keine_mail(auth_client, db, knapp, monkeypatch, grund):
    if grund == "ausgeschaltet":
        speichern({"MAIL_BEI_SCHWAERZUNG": "0", "MAIL_BEI_AUFBUCHUNG": "0"}, "test")
    elif grund == "keine Adresse":
        knapp.email = ""
        db.session.commit()
    else:
        monkeypatch.setattr("config.SMTP_HOST", "")
        monkeypatch.setattr("config.BREVO_SECRET", "")
    _aufbuchen(auth_client, knapp, "-2")
    _aufbuchen(auth_client, knapp, "20")
    db.session.refresh(knapp)
    assert knapp.guthaben == 900
    assert _mails() == []


def test_checkbox_wird_gespeichert(auth_client):
    seite = "/admin/einstellungen/"
    assert 'name="MAIL_BEI_SCHWAERZUNG" value="1"' in auth_client.get(seite).get_data(as_text=True)
    auth_client.post(seite, data={"MAIL_BEI_SCHWAERZUNG": "0"})
    assert 'name="MAIL_BEI_SCHWAERZUNG" value="0"' in auth_client.get(seite).get_data(as_text=True)
    assert auth_client.post(seite, data={"MAIL_BEI_SCHWAERZUNG": "ja"}).status_code == 400
