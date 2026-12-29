"""Rhythmus und nächster Termin einer Aussendung."""
from datetime import datetime, timezone

import pytest

from utils.rhythmus import erster_termin, intervall_tage, naechster_termin, rhythmus_text, zerlegen
from utils.zeit import LOCAL_TZ


def lokal(*args):
    return datetime(*args, tzinfo=LOCAL_TZ).astimezone(timezone.utc)


@pytest.mark.parametrize("frequenz", ["0", "-5", "3651", "abc", "", "1.5", "woche:7", "monat:0", "monat:32", "jahr:1"])
def test_ungueltiger_rhythmus(frequenz):
    with pytest.raises(ValueError):
        zerlegen(frequenz)


def test_alte_werte_gelten_weiter():
    assert zerlegen("monthly") == ("tage", 30)
    assert intervall_tage("0") == 7
    assert intervall_tage("abc") == 7


@pytest.mark.parametrize("frequenz, geplant, jetzt, erwartet", [
    # gezählt wird ab dem geplanten Termin, nicht ab dem verspäteten Versand
    ("7", (2027, 1, 4, 10), (2027, 1, 5, 18), (2027, 1, 11, 10)),
    # mehrere verpasste Termine: einmal weiter in die Zukunft
    ("7", (2027, 1, 4, 10), (2027, 1, 26, 9), (2027, 2, 1, 10)),
    # Termin wäre heute, die Uhrzeit ist aber schon vorbei
    ("7", (2027, 1, 4, 10), (2027, 1, 11, 10), (2027, 1, 18, 10)),
    ("woche:0", (2027, 1, 6, 10), (2027, 1, 6, 10), (2027, 1, 11, 10)),
    # der 31. bleibt der 31., auch nach einem kurzen Monat
    ("monat:31", (2027, 1, 31, 10), (2027, 1, 31, 10), (2027, 2, 28, 10)),
    ("monat:31", (2027, 2, 28, 10), (2027, 2, 28, 10), (2027, 3, 31, 10)),
    ("monat:30", (2028, 1, 30, 10), (2028, 1, 30, 10), (2028, 2, 29, 10)),
    ("monat:1", (2026, 12, 1, 10), (2026, 12, 1, 10), (2027, 1, 1, 10)),
    # Umstellung auf Sommerzeit am 28.03.2027: es bleibt 10 Uhr Ortszeit
    ("7", (2027, 3, 22, 10), (2027, 3, 22, 10), (2027, 3, 29, 10)),
])
def test_naechster_termin(frequenz, geplant, jetzt, erwartet):
    assert naechster_termin(frequenz, lokal(*geplant), lokal(*jetzt)) == lokal(*erwartet)


def test_erster_termin_ist_nie_heute():
    montag = lokal(2027, 1, 4, 8)
    assert erster_termin("7", montag) == lokal(2027, 1, 5, 10)
    assert erster_termin("woche:0", montag) == lokal(2027, 1, 11, 10)
    assert erster_termin("monat:4", montag) == lokal(2027, 2, 4, 10)


def test_rhythmus_text():
    assert [rhythmus_text(f) for f in ("1", "monthly", "woche:4", "monat:31")] == [
        "täglich", "alle 30 Tage", "jeden Freitag", "monatlich am 31.",
    ]
