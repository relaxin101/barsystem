"""QR-Code zum Überweisen."""
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from models import Mitglied
from utils.admin import calc_blacklist
from utils.einstellungen import iban_gueltig, pruefen, speichern
from utils.ueberweisung import betrag_fuer, qr_code, verwendungszweck

IBAN = "AT61 1904 3002 3457 3201"  # Beispiel-IBAN aus der Norm


@pytest.fixture()
def eingerichtet(app):
    speichern({"QR_IBAN": IBAN, "QR_EMPFAENGER": "Testverein"}, "test")


@pytest.fixture()
def suche(app):
    """Wie suche_mitglied auf Postgres. SQLite kennt kein iLike mit ``aktiv = true``."""
    def finden(text, limit=None):
        text = text.lower()
        return [
            m for m in Mitglied.query.filter_by(aktiv=True).order_by(Mitglied.name)
            if text in m.name.lower() or text in (m.nickname or "").lower()
        ][:limit]

    with patch("utils.ueberweisung.suche_mitglied", side_effect=finden):
        yield finden


def _mitglieder(db, *namen):
    """Namen oder (Name, Nickname)."""
    paare = [n if isinstance(n, tuple) else (n, None) for n in namen]
    mitglieder = [Mitglied(name=n, nickname=nick, aktiv=True, guthaben=0) for n, nick in paare]
    db.session.add_all(mitglieder)
    db.session.commit()
    return mitglieder


def _konto_regex():
    """AUTO_KONTO_REGEX und Gruppe aus der .env.example, so wie dotenv sie liest."""
    beispiel = (Path(__file__).parent.parent / ".env.example").read_text("utf-8")
    regex = re.search(r'^AUTO_KONTO_REGEX="(.*)"$', beispiel, re.M).group(1).replace("\\\\", "\\")
    gruppe = int(re.search(r"^AUTO_KONTO_GROUP=(\d+)$", beispiel, re.M).group(1))
    return re.compile(regex, re.MULTILINE), gruppe


def test_verwendungszweck_fuehrt_zum_selben_mitglied(db, suche):
    mitglieder = _mitglieder(
        db, "Jörg Müßig", "Max", "Maximilian", "Max Mustermann", "Dr. Eva Test", "Anna-Lena O'Hara", ("Zoe", "Zoë Ä"),
    )
    regex, gruppe = _konto_regex()
    for m in mitglieder:
        zweck = verwendungszweck(m)
        treffer = regex.search(f"Hallo\nBuchungstext: {zweck}.\nGruß")
        assert suche(treffer.group(gruppe).strip())[0].id == m.id


def test_name_der_bei_anderen_landet(db, suche):
    """Die Auto-Aufbuchung nimmt den alphabetisch ersten Treffer."""
    _, max_, ben, _ = _mitglieder(db, "Anna Max", "Max", ("Ben", "Benno der Erste"), "Anna Ben")
    assert verwendungszweck(max_) is None
    assert verwendungszweck(ben) == "BS Benno der Erste"


def test_gleicher_name_bekommt_keinen_code(db, suche):
    for m in _mitglieder(db, "Max", "Max"):
        assert verwendungszweck(m) is None


@pytest.mark.parametrize("guthaben, betrag", [(-2350, 3350), (-1, 1001), (0, 2000), (500, 2000)])
def test_betrag_hebt_jede_schwaerzung_auf(app, guthaben, betrag):
    assert betrag_fuer(guthaben) == betrag
    m = Mitglied(name="M", guthaben=guthaben, schwaerzungs_grenze=-2000, blacklist=True)
    assert calc_blacklist(m, betrag_fuer(guthaben)) is False


def test_ohne_aufschlag_genau_auf_null(app):
    speichern({"QR_AUFSCHLAG": "0"}, "test")
    assert betrag_fuer(-2350) == 2350


def test_inhalt_des_codes(eingerichtet):
    with patch("utils.ueberweisung.segno.helpers.make_epc_qr") as epc:
        qr_code(3350, "BS Jörg")
    assert epc.call_args.kwargs["iban"] == "AT611904300234573201"
    assert str(epc.call_args.kwargs["amount"]) == "33.5"
    assert epc.call_args.kwargs["text"] == "BS Jörg"


def test_ohne_iban_kein_knopf(client, mitglied):
    assert "Überweisen" not in client.get(f"/bar/buchen?mitglied_id={mitglied.id}").get_data(as_text=True)


def test_buchen_seite_zeigt_den_code(client, db, eingerichtet, suche, mitglied):
    html = client.get(f"/bar/buchen?mitglied_id={mitglied.id}").get_data(as_text=True)
    assert "<svg" in html
    assert "BS Test Mitglied" in html
    assert "Jetzt überweisen" not in html

    mitglied.blacklist, mitglied.guthaben = True, -2350
    db.session.commit()
    html = client.get(f"/bar/buchen?mitglied_id={mitglied.id}").get_data(as_text=True)
    assert "Jetzt überweisen" in html
    assert "33,50" in html


def test_zu_langer_name_verhindert_das_buchen_nicht(client, db, eingerichtet, suche):
    m, = _mitglieder(db, "X" * 200)
    resp = client.get(f"/bar/buchen?mitglied_id={m.id}")
    assert resp.status_code == 200
    assert "<svg" not in resp.get_data(as_text=True)


def test_betrag_mit_komma_aus_der_env(app, monkeypatch):
    monkeypatch.setenv("QR_AUFSCHLAG", "7,50")
    assert betrag_fuer(-100) == 850


@pytest.mark.parametrize("key, wert, knopf", [("QR_AUFSCHLAG", "zehn", True), ("QR_ZWECK", "Barschulden", False)])
def test_tippfehler_in_der_env_verhindert_das_buchen_nicht(client, db, eingerichtet, suche, mitglied, monkeypatch, key, wert, knopf):
    monkeypatch.setenv(key, wert)
    mitglied.guthaben = -100
    db.session.commit()
    resp = client.get(f"/bar/buchen?mitglied_id={mitglied.id}")
    assert resp.status_code == 200
    assert ("Überweisen" in resp.get_data(as_text=True)) is knopf
    assert "<svg" not in resp.get_data(as_text=True)


def test_iban_pruefziffer():
    assert iban_gueltig(IBAN)
    assert iban_gueltig("de89370400440532013000")
    assert not iban_gueltig("AT61 1904 3002 3457 3202")
    assert not iban_gueltig("")


@pytest.mark.parametrize("key, wert", [
    ("QR_IBAN", "AT61 1904 3002 3457 3202"), ("QR_AUFSCHLAG", "-1"), ("QR_STANDARDBETRAG", "0"), ("QR_EMPFAENGER", "x" * 71),
    ("QR_ZWECK", "Barschulden"),
])
def test_falsche_einstellung(app, key, wert):
    assert pruefen({key: wert}).keys() == {key}
