"""Options in contracts at the edges (plan Task 15): the open positions view, the TV
label, the event names and the Telegram texts."""

from datetime import UTC, date, datetime
from decimal import Decimal as D
from types import SimpleNamespace

from smtrading.options.display import (
    EVENT_LABELS,
    option_event_text,
    option_fields,
    option_label,
)

C = SimpleNamespace(underlying="AAPL", expiry=date(2027, 1, 15), strike=D(150), right="call")
NOW = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)


def test_open_view_contracts_and_dte():
    f = option_fields(C, D(200), NOW)
    assert f == {"contracts": 2, "underlying": "AAPL", "expiry": date(2027, 1, 15),
                 "strike": D(150), "right": "call", "dte": 38}
    assert option_fields(C, D(-100), NOW)["contracts"] == -1


def test_tv_option_label():
    assert option_label(C, D(200)) == "2 contr. AAPL call 150 · 15/01"
    put = SimpleNamespace(underlying="SPY", expiry=date(2027, 3, 19), strike=D("412.5"), right="put")
    assert option_label(put, D(100)) == "1 contr. SPY put 412,5 · 19/03"


def test_event_names():
    assert EVENT_LABELS == {"close_before": "chiusa prima della scadenza", "expire": "scaduta",
                            "exercise": "esercitata", "cash_settle": "regolata al valore intrinseco"}


def test_telegram_texts():
    text = option_event_text("option_close_before", {
        "symbol": "AAPL270115C00150000", "contracts": 2, "limit_price": "3.1",
        "expiry": "2027-01-15"}, "Opzioni prova")
    assert text == ("Opzioni prova: 2 contr. AAPL call 150 · 15/01 in chiusura prima della "
                    "scadenza (limite 3,1 $)")
    assert option_event_text("option_expire", {"symbol": "AAPL270115C00150000", "contracts": 1},
                             "P") == "P: 1 contr. AAPL call 150 · 15/01 scaduta senza valore"
    assert "esercitata" in option_event_text(
        "option_exercise", {"symbol": "AAPL270115C00150000", "contracts": 1}, "P")
    assert "regolata al valore intrinseco" in option_event_text(
        "option_cash_settle", {"symbol": "AAPL270115C00150000", "contracts": 1,
                               "intrinsic": "2"}, "P")
    assert option_event_text("other", {}, "P") is None
