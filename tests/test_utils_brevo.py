"""Tests for utils/brevo.py — external HTTP calls are mocked."""
from datetime import timedelta
from unittest.mock import patch

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

from models import Buchung
from utils.zeit import utcnow
from utils.brevo import (
    MailAbgelehnt,
    NichtErreichbar,
    _eur,
    _get_summen,
    _get_verbrauch,
)
from utils.mails import single_mail


@pytest.fixture(autouse=True)
def brevo(monkeypatch):
    monkeypatch.setattr("config.BREVO_SECRET", "test")
    monkeypatch.setattr("config.SMTP_HOST", None)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def test_eur_formats_correctly():
    assert _eur(0) == "€ 0,00"
    assert _eur(100) == "€ 1,00"
    assert _eur(1234) == "€ 12,34"
    assert _eur(-50) == "€ -0,50"


# ---------------------------------------------------------------------------
# DB-dependent helpers
# ---------------------------------------------------------------------------

def test_get_verbrauch_empty(db, mitglied):
    result = _get_verbrauch([mitglied.id], utcnow() - timedelta(days=30))
    assert result == {}


def test_get_verbrauch_with_buchung(db, mitglied, artikel):
    b = Buchung(
        mitglied_id=mitglied.id,
        artikel_id=artikel.id,
        menge=2,
        preis_pro_einheit=artikel.preis,
        gesamtpreis=-(artikel.preis * 2),
        storno=False,
        zeitstempel=utcnow(),
    )
    db.session.add(b)
    db.session.commit()

    result = _get_verbrauch([mitglied.id], utcnow() - timedelta(hours=1))
    assert artikel.name in result[mitglied.id]
    assert "<table" in result[mitglied.id]


def test_get_summen_no_buchungen(db, mitglied):
    assert _get_summen([mitglied.id], utcnow() - timedelta(days=1)) == {}


def test_get_summen_with_buchungen(db, mitglied, artikel):
    b1 = Buchung(
        mitglied_id=mitglied.id, artikel_id=None,
        menge=1, preis_pro_einheit=500, gesamtpreis=500,
        storno=False, zeitstempel=utcnow(),
        beschreibung="Aufladung",
    )
    b2 = Buchung(
        mitglied_id=mitglied.id, artikel_id=artikel.id,
        menge=1, preis_pro_einheit=200, gesamtpreis=-200,
        storno=False, zeitstempel=utcnow(),
    )
    db.session.add_all([b1, b2])
    db.session.commit()

    gutschrift, abbuchung = _get_summen([mitglied.id], utcnow() - timedelta(hours=1))[mitglied.id]
    assert gutschrift == "€ 5,00"
    assert abbuchung == "€ 2,00"


# ---------------------------------------------------------------------------
# single_mail — mock HTTP
# ---------------------------------------------------------------------------

def test_single_mail_calls_brevo_api(app):
    with patch("utils.brevo.requests.post", return_value=_antwort(201)) as mock_post:
        single_mail(
            subject="Test",
            recipient_mail="user@example.com",
            recipient_name="User",
            message="Hello",
            amount="€ 10,00",
        )

    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args.kwargs
    assert call_kwargs["json"]["to"][0]["email"] == "user@example.com"
    assert call_kwargs["timeout"] == 10


def test_nachricht_wird_escaped_zeilenumbruch_bleibt(app):
    with patch("utils.brevo.requests.post", return_value=_antwort(201)) as post:
        single_mail("S", "a@example.com", "A", "Bier <groß>\n& mehr", "€ 0,00", template="brevo:3")

    assert post.call_args.kwargs["json"]["templateId"] == 3
    assert post.call_args.kwargs["json"]["params"]["message"] == "Bier &lt;groß&gt;<br>&amp; mehr"


def _antwort(status, text=""):
    antwort = requests.Response()
    antwort.status_code = status
    antwort._content = text.encode()
    return antwort


@pytest.mark.parametrize("ergebnis, erwartet", [
    (_antwort(400, "ungültige Adresse"), MailAbgelehnt),
    # falscher Schlüssel, betrifft alle Mails
    (_antwort(401), NichtErreichbar),
    # sicher nicht angenommen, später nochmal
    (_antwort(429), NichtErreichbar),
    (requests.ConnectionError(MaxRetryError(None, "/", NewConnectionError(None, "kein Netz"))), NichtErreichbar),
    # hier kann die Mail schon draußen sein: kein neuer Versuch
    (_antwort(502), requests.HTTPError),
    (requests.ReadTimeout("zu langsam"), requests.ReadTimeout),
    (requests.ConnectionError("Verbindung mittendrin abgebrochen"), requests.ConnectionError),
])
def test_single_mail_unterscheidet_fehler(app, ergebnis, erwartet):
    with patch("utils.brevo.requests.post", side_effect=[ergebnis]), pytest.raises(erwartet):
        single_mail("Sub", "x@example.com", "X", "msg", "€ 0,00")


def test_verbrauch_escapet_artikelnamen(db, mitglied, artikel):
    artikel.name = "Bier <groß> & kalt"
    db.session.add(Buchung(
        mitglied_id=mitglied.id, artikel_id=artikel.id, menge=1,
        preis_pro_einheit=200, gesamtpreis=-200, zeitstempel=utcnow(),
    ))
    db.session.commit()

    html = _get_verbrauch([mitglied.id], utcnow() - timedelta(hours=1))[mitglied.id]

    assert "Bier &lt;groß&gt; &amp; kalt</td>" in html
    assert html.startswith("<table")
