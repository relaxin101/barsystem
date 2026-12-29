"""Vorlagen und die zwei Versandwege (SMTP und Brevo-API)."""
import base64
import json
import smtplib
from unittest.mock import MagicMock, patch

import pytest
import requests

from models import Aussendung, Mail, Mitglied
from utils.brevo import MailAbgelehnt, NichtErreichbar, SpaeterNochmal
from utils.einstellungen import einstellung, pruefen, speichern
from utils.mails import einreihen, senden, single_mail, werte_fuer
from utils.vorlagen import farben, jinja_dateien, kontrast, rendern, zerlegen


@pytest.fixture()
def smtp(app, monkeypatch):
    """Falscher SMTP-Server mit STARTTLS, liefert das Server-Objekt."""
    monkeypatch.setattr("config.SMTP_HOST", "smtp.example.org")
    monkeypatch.setattr("config.SMTP_PORT", 587)
    monkeypatch.setattr("config.SMTP_USER", "bar")
    monkeypatch.setattr("config.SMTP_PASSWORD", "geheim")
    speichern({"BREVO_SENDER_MAIL": "bar@example.org", "BREVO_SENDER_NAME": "Bar, Verein"}, "test")
    server = MagicMock()
    server.has_extn.return_value = True
    with patch("utils.smtp.smtplib.SMTP", return_value=server):
        yield server


@pytest.fixture()
def brevo(app, monkeypatch):
    monkeypatch.setattr("config.SMTP_HOST", None)
    monkeypatch.setattr("config.BREVO_SECRET", "test")
    antwort = requests.Response()
    antwort.status_code = 201
    with patch("utils.brevo.requests.post", return_value=antwort) as post:
        yield post


def _senden(**werte):
    single_mail("Betreff <1>", "m@example.org", "Jörg <Müßig>", "Hallo\n<b>du</b>", "€ -5,00", **werte)


@pytest.mark.parametrize("wert", ["jinja:../../config.py", "jinja:gibtsnicht.html", "brevo:abc", "quatsch"])
def test_ungueltige_vorlage(wert):
    with pytest.raises(ValueError):
        zerlegen(wert)


def test_brevo_api_mit_jinja_vorlage_escapet_texte(brevo):
    _senden(verbrauch="<table></table>")

    gesendet = brevo.call_args.kwargs["json"]
    assert "templateId" not in gesendet
    html = gesendet["htmlContent"]
    assert "Jörg &lt;Müßig&gt;" in html
    assert "Hallo<br>&lt;b&gt;du&lt;/b&gt;" in html
    assert "<table></table>" in html
    assert "Standard für alle Mails" not in html  # Jinja-Kommentar


def test_brevo_api_mit_brevo_vorlage(brevo):
    _senden(template="brevo:12")
    gesendet = brevo.call_args.kwargs["json"]
    assert gesendet["templateId"] == 12
    assert gesendet["params"]["amount"] == "€ -5,00"
    assert "htmlContent" not in gesendet


def test_smtp_sendet_verschluesselt_und_nur_mit_jinja(smtp):
    _senden(template="brevo:12")

    reihenfolge = [aufruf[0] for aufruf in smtp.method_calls]
    assert reihenfolge.index("starttls") < reihenfolge.index("login") < reihenfolge.index("send_message")
    mail = smtp.send_message.call_args.args[0]
    assert mail["From"].addresses[0].display_name == "Bar, Verein"
    assert mail["To"].addresses[0].addr_spec == "m@example.org"
    assert "Dein aktuelles Guthaben" in mail.get_body(("html",)).get_content()


@pytest.mark.parametrize("adresse", ["", "kassa@example.org"])
def test_smtp_antworten_an(smtp, adresse):
    speichern({"ANTWORT_ADRESSE": adresse}, "test")
    _senden()
    assert (smtp.send_message.call_args.args[0]["Reply-To"] or "") == adresse


@pytest.mark.parametrize("adresse, erwartet", [("", None), ("kassa@example.org", {"email": "kassa@example.org"})])
def test_brevo_antworten_an(brevo, adresse, erwartet):
    speichern({"ANTWORT_ADRESSE": adresse}, "test")
    _senden()
    assert brevo.call_args.kwargs["json"].get("replyTo") == erwartet


def test_antwort_adresse_wird_geprueft(app):
    assert pruefen({"ANTWORT_ADRESSE": ""}) == {}
    assert pruefen({"ANTWORT_ADRESSE": "kassa@example.org"}) == {}
    for falsch in ("kein-at", "a@example.org, b@example.org", "a@example.org,"):
        assert pruefen({"ANTWORT_ADRESSE": falsch})


@pytest.mark.parametrize("mit_logo", [True, False])
def test_header_und_footer(smtp, monkeypatch, tmp_path, mit_logo):
    if mit_logo:
        (tmp_path / "logo.png").write_bytes(b"\x89PNG")
    monkeypatch.setattr("utils.vorlagen.LOGO", tmp_path / "logo.png")
    _senden()

    mail = smtp.send_message.call_args.args[0]
    html = mail.get_body(("html",)).get_content()
    header, footer = html.split("Hallo ")[0], html.split("Dein aktuelles Guthaben")[1]
    assert "Ergo Bibamus<" in header
    assert "Dein Barsystem." in header
    assert "Betreff &lt;1&gt;" in header
    assert "(m@example.org)" in footer
    assert ("cid:logo" in footer) is mit_logo
    assert [teil["Content-ID"] for teil in mail.walk() if teil.get_content_type() == "image/png"] == ["<logo>"] * mit_logo


def test_brevo_api_ohne_logo(brevo, monkeypatch, tmp_path):
    (tmp_path / "logo.png").write_bytes(b"\x89PNG")
    monkeypatch.setattr("utils.vorlagen.LOGO", tmp_path / "logo.png")
    _senden()
    assert "cid:logo" not in brevo.call_args.kwargs["json"]["htmlContent"]


@pytest.mark.parametrize("farbe, schrift", [("#102030", "#EEEEEE"), ("#FFEE00", "#111111")])
def test_farben_kommen_aus_style_css(monkeypatch, tmp_path, farbe, schrift):
    (tmp_path / "css").mkdir()
    (tmp_path / "css" / "style.css").write_text(
        f":root {{ --primary-main: {farbe}; --text-dark: #111111; --text-light: #EEEEEE; --primary-light: red; }}", "utf-8",
    )
    monkeypatch.setattr("utils.vorlagen.STATIC", tmp_path)
    html = rendern("standard.html", {})
    assert f'bgcolor="{farbe}" style="padding:24px;color:{schrift};"' in html
    assert "#F0EDF8" in html  # "red" ist kein #rrggbb


def test_jede_vorlage_hat_rahmen_und_nachricht():
    dateien = jinja_dateien()
    assert "layout.jinja" not in dateien
    for datei in dateien:
        html = rendern(datei, {"title": "Betreff", "message": "Die Nachricht", "amount": "€ 1,00", "email": "m@example.org"})
        for text in ("Dein Barsystem.", "Betreff", "Die Nachricht", "€ 1,00", "(m@example.org)"):
            assert text in html, datei


def test_vorlage_guthaben_ohne_tabelle():
    werte = {"amount": "€ 5,00", "gutschrift": "€ 20,00", "abbuchung": "€ 15,00", "verbrauch": "TABELLE"}
    html = rendern("guthaben.html", werte)
    assert "Eingezahlt: € 20,00<br>Verbraucht: € 15,00" in html
    assert "TABELLE" not in html
    assert "TABELLE" in rendern("standard.html", werte)
    assert "Eingezahlt" not in rendern("guthaben.html", werte | {"gutschrift": "€ 0,00", "abbuchung": "€ 0,00"})


def test_schrift_ist_lesbar():
    palette = farben()
    for hintergrund in ("primary_main", "primary_secondary"):
        assert max(kontrast(palette[hintergrund], palette[s]) for s in ("text_dark", "text_light")) >= 4.5


def test_smtp_ohne_verschluesselung_kein_passwort(smtp):
    smtp.has_extn.return_value = False
    with pytest.raises(NichtErreichbar, match="Verschlüsselung"):
        _senden()
    smtp.login.assert_not_called()
    smtp.send_message.assert_not_called()


@pytest.mark.parametrize("schritt, fehler, erwartet", [
    ("login", smtplib.SMTPAuthenticationError(535, b"nein"), NichtErreichbar),
    ("starttls", OSError("weg"), NichtErreichbar),
    ("login", UnicodeEncodeError("ascii", "gehürm", 3, 4, "nein"), NichtErreichbar),
    ("send_message", smtplib.SMTPRecipientsRefused({"m@example.org": (451, b"Greylisted")}), SpaeterNochmal),
    ("send_message", smtplib.SMTPDataError(452, b"zu viele"), SpaeterNochmal),
    ("send_message", smtplib.SMTPDataError(554, b"Spam"), MailAbgelehnt),
    ("send_message", smtplib.SMTPRecipientsRefused({"m@example.org": (550, b"unbekannt")}), MailAbgelehnt),
    # nach dem Senden abgerissen: kann angekommen sein
    ("send_message", smtplib.SMTPServerDisconnected("weg"), smtplib.SMTPServerDisconnected),
    ("send_message", TimeoutError(), TimeoutError),
])
def test_smtp_unterscheidet_fehler(smtp, schritt, fehler, erwartet):
    getattr(smtp, schritt).side_effect = fehler
    with pytest.raises(erwartet):
        _senden()


def test_smtp_fehler_beim_abmelden_ist_egal(smtp):
    smtp.quit.side_effect = smtplib.SMTPServerDisconnected("weg")
    _senden()


def test_zeilenumbruch_im_betreff_wird_abgelehnt(smtp):
    with pytest.raises(MailAbgelehnt):
        single_mail("Betreff\nBcc: x@example.org", "m@example.org", "M", "Text", "0")


def test_smtp_limit_pro_lauf(smtp, db):
    for i in range(12):
        einreihen("aussendung", f"m{i}@example.org", "M", "S", {
            "nachricht": "N", "vorlage": "", "guthaben": "0",
        })
    db.session.commit()

    gesendet = []
    for _ in range(3):
        senden()
        gesendet.append(Mail.query.filter_by(status="gesendet").count())
    assert gesendet == [5, 10, 12]


def test_kaputte_vorlage_sendet_nichts(brevo):
    with patch("utils.vorlagen.rendern", side_effect=ZeroDivisionError("Fehler in Zeile 3")), \
            pytest.raises(MailAbgelehnt, match="Zeile 3"):
        _senden()
    brevo.assert_not_called()


def test_ohne_versandweg_bleibt_die_mail_offen(app, monkeypatch):
    monkeypatch.setattr("config.SMTP_HOST", "")
    monkeypatch.setattr("config.BREVO_SECRET", "")
    with pytest.raises(NichtErreichbar, match="Kein Mailversand"):
        _senden()


def test_alte_brevo_id_aus_der_env_gilt_weiter(app, monkeypatch):
    monkeypatch.setenv("BREVO_TEMPLATE", "12")
    assert einstellung("BREVO_TEMPLATE") == "brevo:12"
    monkeypatch.setenv("BREVO_TEMPLATE", "0")
    assert einstellung("BREVO_TEMPLATE") == "jinja:standard.html"
    assert pruefen({"BREVO_TEMPLATE": "jinja:weg.html"}).keys() == {"BREVO_TEMPLATE"}


def test_auswahl_zeigt_die_herkunft(auth_client, brevo):
    with patch("blueprints.admin.aussendungen.brevo_vorlagen", return_value=[(12, "Monatsinfo")]):
        daten = auth_client.get("/admin/aussendungen/vorlagen").get_json()
    assert {"wert": "jinja:standard.html", "name": "[Jinja] standard.html"} in daten["gruppen"]["Jinja (static/mail)"]
    assert daten["gruppen"]["Brevo"] == [{"wert": "brevo:12", "name": "[Brevo] Monatsinfo (ID 12)"}]


def test_auswahl_ohne_brevo_verbindung(auth_client, brevo):
    with patch("blueprints.admin.aussendungen.brevo_vorlagen", side_effect=requests.ConnectionError):
        daten = auth_client.get("/admin/aussendungen/vorlagen").get_json()
    assert "Brevo" not in daten["gruppen"]
    assert "nicht geladen" in daten["hinweis"]


@pytest.mark.parametrize("wert, spalten", [
    ("jinja:standard.html", ("standard.html", None)), ("brevo:12", (None, 12)), ("", (None, None)),
])
def test_aussendung_speichert_die_vorlage(auth_client, db, wert, spalten):
    antwort = auth_client.post("/admin/aussendungen/create", json={"subject": "S", "message": "M", "vorlage": wert})
    assert antwort.get_json()["success"] is True
    a = Aussendung.query.one()
    assert (a.mail_vorlage, a.brevo_template) == spalten
    assert auth_client.get(f"/admin/aussendungen/get/{a.id}").get_json()["aussendung"]["vorlage"] == wert


def test_protokoll_nennt_die_verwendete_vorlage(auth_client, db, brevo, mitglied):
    mitglied.email = "m@example.org"
    db.session.commit()
    auth_client.post("/admin/aussendungen/send", json={"subject": "S", "message": "M", "alle_mitglieder": True})
    assert json.loads(Mail.query.one().daten)["vorlage"] == "jinja:standard.html"
    assert "[Jinja] standard.html" in auth_client.get("/admin/aussendungen/").get_data(as_text=True)


@pytest.fixture()
def schuldner(db, monkeypatch):
    speichern({"QR_IBAN": "AT61 1904 3002 3457 3201", "QR_EMPFAENGER": "Bar & Co"}, "test")
    m = Mitglied(name="Jörg", email="m@example.org", guthaben=-2350, aktiv=True)
    db.session.add(m)
    db.session.commit()
    monkeypatch.setattr("utils.ueberweisung.suche_mitglied", lambda text, limit=None: [m])
    return m


def _einreihen(db, mitglied):
    einreihen("schwaerzung", mitglied.email, mitglied.name, "S", werte_fuer(mitglied, "N", "jinja:standard.html"))
    db.session.commit()


def test_smtp_mail_zeigt_den_qr_code_im_text(smtp, db, schuldner):
    _einreihen(db, schuldner)
    senden()

    mail = smtp.send_message.call_args.args[0]
    html = mail.get_body(("html",)).get_content()
    assert 'src="cid:qr"' in html
    assert "Betrag: € 33,50<br>An: Bar &amp; Co<br>" in html
    assert "Verwendungszweck: BS Jörg" in html
    bild, = [teil for teil in mail.walk() if teil["Content-ID"] == "<qr>"]
    assert bild.get_content_type() == "image/png"
    assert bild.get_content_disposition() == "inline"
    assert bild.get_content().startswith(b"\x89PNG")


def test_brevo_mail_hat_den_qr_code_im_anhang(brevo, db, schuldner):
    _einreihen(db, schuldner)
    senden()

    gesendet = brevo.call_args.kwargs["json"]
    assert "Der QR-Code ist im Anhang." in gesendet["htmlContent"]
    anhang, = gesendet["attachment"]
    assert base64.b64decode(anhang["content"]).startswith(b"\x89PNG")


@pytest.mark.parametrize("grund", ["im Plus", "keine IBAN", "Name nicht eindeutig", "Mitglied gelöscht"])
def test_mail_ohne_qr_code(brevo, db, schuldner, monkeypatch, grund):
    if grund == "im Plus":
        schuldner.guthaben = 100
    elif grund == "keine IBAN":
        speichern({"QR_IBAN": ""}, "test")
    elif grund == "Name nicht eindeutig":
        monkeypatch.setattr("utils.ueberweisung.suche_mitglied", lambda text, limit=None: [])
    _einreihen(db, schuldner)
    if grund == "Mitglied gelöscht":
        db.session.delete(schuldner)
        db.session.commit()
    senden()

    assert Mail.query.one().status == "gesendet"
    assert "attachment" not in brevo.call_args.kwargs["json"]
    assert "QR-Code" not in brevo.call_args.kwargs["json"]["htmlContent"]


def test_geschwaerzt_im_plus_bekommt_den_standardbetrag(app):
    m = Mitglied(id=1, name="M", guthaben=500, blacklist=True)
    assert werte_fuer(m, "N", "")["qr"] == {"mitglied_id": 1, "betrag": 2000}
