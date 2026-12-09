"""The «Segnali» payload as the page caches it: only triggered entries of real-money portfolios, held symbols left
out, one per symbol."""

from smtrading.podcast.fatti import segnali_scattati

REA = "8f0c2a4e-0000-0000-0000-000000000001"
LAB = "8f0c2a4e-0000-0000-0000-000000000002"


def _sym(symbol, now=False, closed=False, position=None, distance="0.5"):
    return {"symbol": symbol, "last": "100", "indicator": "rsi", "value_closed": "30", "value_now": "29",
            "threshold": "30", "direction": "below", "distance": distance, "triggered_closed": closed,
            "triggered_now": now, "as_of": "2026-12-09T15:50:00Z", "position": position, "open_entry": None,
            "exit": None, "filters": []}


BODY = {"as_of": "2026-12-09T15:50:00Z", "portfolios": [
    {"portfolio_id": REA, "portfolio_name": "Portafoglio Reale Alpaca", "portfolio_code": "REA", "strategies": [
        {"ref": "STR-406", "name": "Rimbalzo RSI", "type": "rsi_reversion", "params": {}, "timeframe": "1d",
         "status": "approved", "intraday": False,
         "symbols": [_sym("MCK", now=True, closed=True), _sym("PH", now=True), _sym("AAPL"),
                     _sym("MSI", now=True, position={"qty": "0.035", "avg_price": "564.55"})]},
        {"ref": "STR-410", "name": "", "type": "breakout", "params": {}, "timeframe": "1d", "status": "approved",
         "intraday": False, "symbols": [_sym("BSX", now=True), _sym("REGN", now=True, closed=True),
                                        _sym("MCK", closed=True)]}]},
    {"portfolio_id": LAB, "portfolio_name": "Laboratorio", "portfolio_code": "LAB", "strategies": [
        {"ref": "STR-900", "name": "Prova", "type": "x", "params": {}, "timeframe": "1d", "status": "approved",
         "intraday": False, "symbols": [_sym("TSLA", now=True)]}]},
]}


def test_triggered_on_real_portfolios_only():
    assert segnali_scattati(BODY, {REA}) == [("MCK", "Rimbalzo RSI"), ("PH", "Rimbalzo RSI"),
                                             ("BSX", "STR-410"), ("REGN", "STR-410")]


def test_nothing_without_real_portfolios_or_payload():
    assert segnali_scattati(BODY, set()) == []
    assert segnali_scattati({}, {REA}) == []
