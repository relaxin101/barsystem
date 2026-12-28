"""Versand über einen SMTP-Server (eigener Mailserver oder Brevo-Relay)."""

import contextlib
import smtplib
import ssl
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import config
from utils.brevo import MailAbgelehnt, NichtErreichbar, SpaeterNochmal
from utils.einstellungen import einstellung

TIMEOUT = 10


def _verbinden():
    """Verbindet und meldet sich an. Das Passwort geht nie unverschlüsselt raus."""
    kontext = ssl.create_default_context()
    if config.SMTP_PORT == 465:
        server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=TIMEOUT, context=kontext)
    else:
        server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=TIMEOUT)
    try:
        if config.SMTP_PORT != 465:
            server.ehlo()
            if server.has_extn("starttls"):
                server.starttls(context=kontext)
            elif config.SMTP_USER:
                raise NichtErreichbar("Der SMTP-Server bietet keine Verschlüsselung an.")
        if config.SMTP_USER:
            server.login(config.SMTP_USER, config.SMTP_PASSWORD or "")
    except Exception:
        server.close()
        raise
    return server


def _nachricht(betreff, adresse, name, text, html, bilder):
    absender = einstellung("BREVO_SENDER_MAIL")
    nachricht = EmailMessage()
    nachricht["Subject"] = betreff
    nachricht["From"] = Address(einstellung("BREVO_SENDER_NAME"), addr_spec=absender)
    nachricht["To"] = Address(name or "", addr_spec=adresse)
    if antwort := einstellung("ANTWORT_ADRESSE"):
        nachricht["Reply-To"] = Address(addr_spec=antwort)
    nachricht["Date"] = formatdate()
    nachricht["Message-ID"] = make_msgid(domain=absender.partition("@")[2])
    nachricht.set_content(text)
    nachricht.add_alternative(html, subtype="html")
    for cid, png in bilder.items():
        nachricht.get_body(("html",)).add_related(
            png, "image", "png", cid=f"<{cid}>", disposition="inline", filename=f"{cid}.png",
        )
    return nachricht


def _abgelehnt(code):
    """4xx heißt "später nochmal", z. B. bei Greylisting. Alles andere ist endgültig."""
    return SpaeterNochmal if 400 <= code < 500 else MailAbgelehnt


def smtp_senden(betreff, adresse, name, text, html, bilder):
    """bilder: {cid: PNG}, im HTML als <img src="cid:...">.

    Wirft NichtErreichbar, SpaeterNochmal oder MailAbgelehnt, sonst wie utils.brevo.brevo_senden.
    """
    try:
        nachricht = _nachricht(betreff, adresse, name, text, html, bilder)
    except Exception as e:  # z. B. ungültige Adresse oder Zeilenumbruch im Betreff
        raise MailAbgelehnt(f"Mail nicht erstellbar: {e}") from e

    try:
        server = _verbinden()
    except NichtErreichbar:
        raise
    except UnicodeError as e:
        raise NichtErreichbar("SMTP_USER oder SMTP_PASSWORD enthält Sonderzeichen, die SMTP nicht erlaubt.") from e
    except Exception as e:  # bis hierher ging sicher nichts raus
        raise NichtErreichbar(f"SMTP-Server: {e}") from e

    try:
        server.send_message(nachricht)
    except smtplib.SMTPRecipientsRefused as e:
        code = next(iter(e.recipients.values()))[0]
        raise _abgelehnt(code)(f"SMTP-Server: {e}") from e
    except smtplib.SMTPResponseException as e:
        raise _abgelehnt(e.smtp_code)(f"SMTP-Server: {e}") from e
    except smtplib.SMTPNotSupportedError as e:
        raise MailAbgelehnt(f"SMTP-Server: {e}") from e
    finally:
        # Ein Fehler beim Abmelden ändert nichts mehr am Ergebnis
        with contextlib.suppress(Exception):
            server.quit()
        server.close()
