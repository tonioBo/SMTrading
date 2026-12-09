"""The declaration of a lab strategy and the parsing of the signals the cage returns."""

from datetime import date
from decimal import Decimal

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.declaration import parse_declaration, parse_signals

DESC = "Compra quando il prezzo rimbalza dopo tre giorni di calo."


def decl(**kw):
    return {"universe": ["AAPL"], "description": DESC, **kw}


def test_minimal_declaration_adds_daily_bars():
    d = parse_declaration(decl())
    assert d.universe == ["AAPL"] and d.sets == ["bars_1d"]
    assert d.warmup_days == 0 and d.stop_pct is None and d.macro_series == []


def test_declaration_normalises_symbols_and_sets():
    d = parse_declaration(decl(universe=[" aapl", "MSFT", "AAPL"], sets=["news", "macro", "bars_1d"],
                               macro_series=["DGS10"], warmup_days=250, stop_pct="7.5"))
    assert d.universe == ["AAPL", "MSFT"]
    assert d.sets == ["bars_1d", "news", "macro"] and d.stop_pct == Decimal("7.5")


def test_snapshot_sets_are_declarable():
    d = parse_declaration(decl(sets=["sestante", "fundamentals_daily", "news"]))
    assert d.sets == ["bars_1d", "news", "fundamentals_daily", "sestante"]


@pytest.mark.parametrize("raw,field", [
    (decl(sets=["bars_1d", "twitter"]), "sets"),
    (decl(universe=[]), "universe"),
    (decl(universe=[f"S{i}" for i in range(51)]), "universe"),
    (decl(description="corta"), "description"),
    (decl(warmup_days=2001), "warmup_days"),
    (decl(stop_pct=60), "stop_pct"),
    (decl(macro_series=["DGS10"]), "macro_series"),  # macro series without the macro set
    (decl(colour="blu"), "declaration"),
])
def test_declaration_rejects(raw, field):
    with pytest.raises(SMTError) as e:
        parse_declaration(raw)
    assert e.value.code == ErrorCode.INVALID_ORDER
    assert field in e.value.details["field"]


DAYS = {"AAA": [date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3)]}


def test_signals_missing_days_are_hold():
    out = parse_signals({"AAA": {"2024-01-02": "buy"}}, DAYS)
    assert out == {"AAA": ["hold", "buy", "hold"]}


def test_symbol_without_signals_is_all_hold():
    assert parse_signals({}, DAYS) == {"AAA": ["hold"] * 3}


@pytest.mark.parametrize("raw,needle", [
    ({"ZZZ": {"2024-01-02": "buy"}}, "ZZZ"),
    ({"AAA": {"2024-01-02": "BUY"}}, "BUY"),
    ({"AAA": {"2024-01-05": "buy"}}, "2024-01-05"),
    ({"AAA": {"2024-01-02": "nan"}}, "nan"),
    ({"AAA": "buy"}, "AAA"),
])
def test_signal_shape_errors(raw, needle):
    with pytest.raises(SMTError) as e:
        parse_signals(raw, DAYS)
    assert e.value.code == ErrorCode.INVALID_ORDER and needle in e.value.message


def test_classified_news_set_is_declarable():
    d = parse_declaration(decl(sets=["notizie_classificate", "news"]))
    assert d.sets == ["bars_1d", "news", "notizie_classificate"]


def test_classified_news_known_at():
    from datetime import UTC, datetime

    from smtrading.lab.data import news_class_known_at
    pub = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    assert news_class_known_at(pub, datetime(2026, 12, 8, 10, 5, tzinfo=UTC)) == datetime(2026, 12, 8, 10, 20,
                                                                                         tzinfo=UTC)
    # a news item found later (the backfill of a provider's archive): when SMTrading saw it + 15 minutes
    seen = datetime(2027, 3, 1, 9, 0, tzinfo=UTC)
    assert news_class_known_at(pub, seen) == datetime(2027, 3, 1, 9, 15, tzinfo=UTC)
    assert news_class_known_at(pub, None) == datetime(2026, 12, 8, 10, 15, tzinfo=UTC)
