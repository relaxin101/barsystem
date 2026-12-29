"""Warteschlange und Protokoll für Mails."""
import json
from datetime import timedelta
from unittest.mock import patch

import pytest

from models import Artikel, Buchung, Mail, Mitglied
from utils.brevo import MailAbgelehnt, NichtErreichbar, SpaeterNochmal
from utils.einstellungen import pruefen, speichern
from utils.mails import einreihen, empfaenger_abfrage, protokoll, senden, versand_einreihen
from utils.zeit import utcnow

DATEN = {
    "nachricht": "Hallo", "vorlage": "brevo:7", "guthaben": "€ 1,00",
    "verbrauch": None, "gutschrift": None, "abbuchung": None,
}


def _mail(db, art="aussendung", **werte):
    einreihen(art, "a@example.com", "A", "Betreff", DATEN)
    db.session.flush()
    mail = Mail.query.order_by(Mail.id.desc()).first()
    for name, wert in werte.items():
        setattr(mail, name, wert)
    db.session.commit()
    return mail


def test_gesendete_mail_geht_nur_einmal_raus(db):
    mail = _mail(db)
    with patch("utils.mails.single_mail") as single:
        senden()
        senden()

    single.assert_called_once()
    assert single.call_args.kwargs["recipient_mail"] == "a@example.com"
    assert single.call_args.kwargs["template"] == "brevo:7"
    assert mail.status == "gesendet"
    assert mail.gesendet_am is not None


@pytest.mark.parametrize("fehler, status", [
    (MailAbgelehnt("Postfach unbekannt"), "fehler"),
    (TimeoutError("zu langsam"), "unklar"),
])
def test_fehler_wird_eingetragen_und_nicht_wiederholt(db, fehler, status):
    mail = _mail(db)
    danach = _mail(db)
    with patch("utils.mails.single_mail", side_effect=[fehler, None]) as single:
        senden()
        senden()

    assert single.call_count == 2
    assert mail.status == status
    assert str(fehler) in mail.fehler
    assert danach.status == "gesendet"


def test_ohne_verbindung_bleibt_alles_offen(db):
    erste, zweite = _mail(db), _mail(db)
    with patch("utils.mails.single_mail", side_effect=NichtErreichbar("weg")) as single:
        senden()

    single.assert_called_once()
    assert [erste.status, zweite.status] == ["offen", "offen"]
    assert erste.fehler == "weg"

    with patch("utils.mails.single_mail"):
        senden()
    assert [erste.status, erste.fehler] == ["gesendet", None]


def test_vorerst_abgelehnte_mail_haelt_die_anderen_nicht_auf(db, monkeypatch):
    monkeypatch.setattr("utils.mails.MAX_PRO_LAUF", 1)
    erste, zweite = _mail(db), _mail(db)
    with patch("utils.mails.single_mail", side_effect=[SpaeterNochmal("451"), None, None]):
        senden()
        senden()
        assert [erste.status, zweite.status] == ["offen", "gesendet"]
        senden()
    assert erste.status == "gesendet"


def test_status_ist_vor_dem_senden_gespeichert(db):
    """Stirbt der Prozess mitten im Versand, geht die Mail nicht nochmal raus."""
    mail = _mail(db)

    def absturz(**kwargs):
        db.session.rollback()  # was jetzt nicht committet ist, wäre weg
        assert db.session.get(Mail, mail.id).status == "laeuft"
        raise KeyboardInterrupt

    with patch("utils.mails.single_mail", side_effect=absturz), pytest.raises(KeyboardInterrupt):
        senden()
    db.session.rollback()

    with patch("utils.mails.single_mail") as single:
        senden()
    single.assert_not_called()
    assert mail.status == "unklar"


def test_alte_mails_verfallen(db):
    mail = _mail(db, erstellt_am=utcnow() - timedelta(hours=25))
    with patch("utils.mails.single_mail") as single:
        senden()
    single.assert_not_called()
    assert mail.status == "verworfen"


def test_benachrichtigung_ueberholt_aussendung(db):
    _mail(db)
    _mail(db, art="schwaerzung", empfaenger="eilig@example.com")
    with patch("utils.mails.single_mail") as single:
        senden()
    assert single.call_args_list[0].kwargs["recipient_mail"] == "eilig@example.com"


def test_empfaenger(db):
    bier = Artikel(name="Bier", preis=100)
    durstig, frueher, schwarz, weg = (
        Mitglied(name="Durstig", guthaben=0, aktiv=True),
        Mitglied(name="Früher", guthaben=0, aktiv=True),
        Mitglied(name="Schwarz", guthaben=0, aktiv=True, blacklist=True),
        Mitglied(name="Weg", guthaben=0, aktiv=False, blacklist=True),
    )
    db.session.add_all([bier, durstig, frueher, schwarz, weg])
    db.session.flush()
    for m, tage in ((durstig, 1), (durstig, 2), (frueher, 20), (weg, 1)):
        db.session.add(Buchung(
            mitglied_id=m.id, artikel_id=bier.id, menge=1, preis_pro_einheit=100,
            gesamtpreis=-100, zeitstempel=utcnow() - timedelta(days=tage),
        ))
    db.session.commit()

    def namen(*args):
        return sorted(m.name for m in empfaenger_abfrage(*args))

    assert namen(True, 0) == ["Durstig", "Früher", "Schwarz"]
    assert namen(False, 7) == ["Durstig"]
    assert namen(False, 0) == ["Schwarz"]


def test_versand_haelt_die_werte_je_mitglied_fest(db, artikel):
    a = Mitglied(name="A", email="a@example.com", guthaben=-400, aktiv=True)
    b = Mitglied(name="B", email="b@example.com", guthaben=100, aktiv=True)
    db.session.add_all([a, b])
    db.session.flush()
    for m, menge in ((a, 2), (b, 1)):
        db.session.add(Buchung(
            mitglied_id=m.id, artikel_id=artikel.id, menge=menge, preis_pro_einheit=200,
            gesamtpreis=-200 * menge, zeitstempel=utcnow(),
        ))
    db.session.commit()

    versand_einreihen("S", "M", False, 7, None)
    db.session.commit()

    mails = Mail.query.order_by(Mail.empfaenger).all()
    daten = [json.loads(m.daten) for m in mails]
    assert [d["guthaben"] for d in daten] == ["€ -4,00", "€ 1,00"]
    assert [d["abbuchung"] for d in daten] == ["€ 4,00", "€ 2,00"]
    assert all("Test Bier" in d["verbrauch"] for d in daten)
    assert mails[0].erstellt_am == mails[1].erstellt_am


def test_personendaten_verschwinden_nach_90_tagen(db):
    alt = _mail(db, status="fehler", fehler="550 a@example.com unbekannt", erstellt_am=utcnow() - timedelta(days=91))
    neu = _mail(db, status="gesendet", erstellt_am=utcnow() - timedelta(days=89))
    senden()

    assert (alt.empfaenger, alt.empfaenger_name, alt.daten) == (None, None, None)
    assert alt.fehler == "550 [Adresse entfernt] unbekannt"
    assert (alt.betreff, alt.status) == ("Betreff", "fehler")
    assert neu.empfaenger == "a@example.com"


def test_protokoll_zaehlt_je_versand(auth_client, db):
    db.session.add_all(
        [Mitglied(name=f"M{i}", email=f"m{i}@example.com", guthaben=0, aktiv=True) for i in range(4)]
        + [Mitglied(name="Ohne", guthaben=0, aktiv=True)]
    )
    versand_einreihen("Erste", "Text <b>eins</b>", True, 0, None)
    versand_einreihen("Zweite", "Text zwei", True, 0, None)
    db.session.commit()
    for mail, status in zip(Mail.query.filter_by(betreff="Erste").order_by(Mail.id), ("gesendet", "fehler", "unklar")):
        mail.status = status
    db.session.commit()

    (zweite, erste), _ = protokoll()
    assert zweite.betreff == "Zweite"
    assert (erste.empfaenger, erste.gesendet, erste.fehler, erste.offen, erste.ohne_adresse) == (5, 1, 2, 1, 1)

    assert "Erste" in auth_client.get("/admin/aussendungen/").get_data(as_text=True)
    html = auth_client.get(f"/admin/aussendungen/protokoll/{erste.id}").get_data(as_text=True)
    assert "Text &lt;b&gt;eins&lt;/b&gt;" in html
    assert "m3@example.com" in html
    assert "keine E-Mail-Adresse" in html


def test_benachrichtigungen_verdraengen_keine_aussendung(db):
    _mail(db)
    for _ in range(4):
        _mail(db, art="aufbuchung")
    versaende, _ = protokoll(limit=3)
    assert [v.art for v in versaende] == ["aufbuchung"] * 3 + ["aussendung"]


def test_protokoll_nur_mit_anmeldung(client, db):
    mail = _mail(db)
    assert client.get(f"/admin/aussendungen/protokoll/{mail.id}").status_code == 302


@pytest.fixture()
def admins(app):
    speichern({"ADMIN_ADRESSEN": "eins@example.com, zwei@example.com,eins@example.com"}, "test")


def _aussendung_an(db, anzahl):
    db.session.add_all([Mitglied(name=f"M{i}", email=f"m{i}@example.com", guthaben=0, aktiv=True) for i in range(anzahl)])
    versand_einreihen("Info", "Text", True, 0, None)
    db.session.commit()


def _admin_mails():
    return Mail.query.filter_by(art="admin").order_by(Mail.id).all()


def test_admins_bekommen_eine_mail_je_fehlgeschlagener_aussendung(db, admins, monkeypatch):
    monkeypatch.setattr("utils.mails.MAX_PRO_LAUF", 2)
    _aussendung_an(db, 3)
    with patch("utils.mails.single_mail", side_effect=[MailAbgelehnt("nein"), None, None]):
        senden()
        assert _admin_mails() == []  # eine Mail wartet noch
        senden()

    assert [m.empfaenger for m in _admin_mails()] == ["eins@example.com", "zwei@example.com"]
    nachricht = json.loads(_admin_mails()[0].daten)["nachricht"]
    assert "Gesendet: 2\nFehlgeschlagen: 1\n" in nachricht

    # Auch die Admin-Mail scheitert: das löst keine weitere aus, eine kaputte Adresse hält die andere nicht auf
    with patch("utils.mails.single_mail", side_effect=[MailAbgelehnt("nein"), None]):
        senden()
        senden()
    assert [m.status for m in _admin_mails()] == ["fehler", "gesendet"]


def test_admins_erfahren_von_verfallenen_mails(db, admins):
    _aussendung_an(db, 2)
    Mail.query.update({"erstellt_am": utcnow() - timedelta(hours=25)})
    db.session.commit()
    with patch("utils.mails.single_mail"):
        senden()
        senden()
    assert len(_admin_mails()) == 2


def test_ohne_fehler_keine_admin_mail(db, admins):
    _aussendung_an(db, 2)
    with patch("utils.mails.single_mail"):
        senden()
    assert _admin_mails() == []


def test_fehlgeschlagene_benachrichtigung_steht_nur_im_protokoll(db, admins):
    _mail(db, art="schwaerzung")
    with patch("utils.mails.single_mail", side_effect=MailAbgelehnt("nein")):
        senden()
    assert _admin_mails() == []


def test_admin_adressen_werden_geprueft(app):
    assert pruefen({"ADMIN_ADRESSEN": "a@example.com, b@example.com"}) == {}
    assert pruefen({"ADMIN_ADRESSEN": ""}) == {}
    assert "kein-at" in pruefen({"ADMIN_ADRESSEN": "a@example.com, kein-at"})["ADMIN_ADRESSEN"]
