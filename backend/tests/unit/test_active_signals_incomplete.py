"""get_active_signals and an incomplete strategy (18/12/2026, STR-503): the exits of the held symbols that were
evaluated are given, and (19/12) so are the entries of the symbols evaluated; the symbols not evaluated are named."""

from types import SimpleNamespace

from smtrading.mcp.tools_signals import NOTE, active_signals

P = SimpleNamespace(id="p1", name="Reale", code="RIT")


def _sym(symbol, *, entry=False, held=False, exit_=None, value="50"):
    return {"symbol": symbol, "last": "100", "indicator": "RSI 14", "value_closed": value, "value_now": None,
            "threshold": "35" if value else None, "direction": "below", "distance": "1", "triggered_closed": entry,
            "triggered_now": entry if value else None, "as_of": "2026-12-17T00:00:00+00:00",
            "position": {"qty": "2", "avg_price": "69"} if held else None, "open_entry": False, "filters": [],
            "exit": None if exit_ is None else {"rule": "RSI 14 sopra 75", "value": "80", "threshold": "75",
                                                "distance": "-5", "triggered": exit_}}


def _answer(status, symbols):
    body = {"as_of": "x", "portfolios": [{"portfolio_id": "p1", "strategies": [
        {"ref": "STR-503", "name": "n", "type": "rsi_reversion", "timeframe": "1d", "status": status,
         "symbols": symbols}]}]}
    [p] = active_signals(body, {"p1": P})["portfolios"]
    return p


def test_signals_of_the_evaluated_symbols_given_and_marked():
    p = _answer("dati incompleti", [_sym("ABI.BR", held=True, exit_=True), _sym("SAP.DE", entry=True),
                                    _sym("BBVA.MC", value=None)])
    x, e = p["signals"]
    assert (x["side"], x["symbol"], x["held"], x["qty"], x["incomplete"]) == ("exit", "ABI.BR", True, "2", True)
    assert (e["side"], e["symbol"], e["held"], e["value"], e["incomplete"]) == ("entry", "SAP.DE", False, "50", True)
    assert (p["signals_now"], p["strategies"], p["not_evaluated"], p["symbols_watched"]) == (2, 1, 1, 0)
    assert p["not_evaluated_strategies"] == [
        {"strategy_id": "STR-503", "status": "dati incompleti", "symbols": ["BBVA.MC"], "held": []}]


def test_a_held_symbol_not_evaluated_is_named():
    p = _answer("dati incompleti", [_sym("ABI.BR", held=True, value=None), _sym("SAP.DE")])
    assert p["signals"] == []
    assert p["not_evaluated_strategies"][0]["symbols"] == p["not_evaluated_strategies"][0]["held"] == ["ABI.BR"]


def test_a_complete_strategy_answers_as_before():
    p = _answer("ok", [_sym("ABI.BR", held=True, exit_=True), _sym("SAP.DE", entry=True)])
    assert [(x["side"], x["symbol"]) for x in p["signals"]] == [("exit", "ABI.BR"), ("entry", "SAP.DE")]
    assert all("incomplete" not in x for x in p["signals"]) and "not_evaluated_strategies" not in p


def test_an_entry_without_its_own_values_stays_withheld():
    half = {**_sym("SAP.DE", entry=True), "threshold": None}
    lab = {**_sym("BMW.DE", value=None), "triggered_now": True}  # an incomplete lab strategy: no values
    p = _answer("dati incompleti", [half, lab])
    assert p["signals"] == []
    assert p["not_evaluated_strategies"][0]["symbols"] == ["SAP.DE", "BMW.DE"]


def test_the_note_says_what_incomplete_means():
    """The pinned description does not name the mark: the answer explains it, only when it is there."""
    def note(status):
        body = {"as_of": "x", "portfolios": [{"portfolio_id": "p1", "strategies": [
            {"ref": "STR-503", "status": status, "symbols": [_sym("SAP.DE", entry=True), _sym("X", value=None)]}]}]}
        return active_signals(body, {"p1": P})["note"]

    assert note("ok") == NOTE
    assert note("dati incompleti").startswith(NOTE)
    assert "valid" in note("dati incompleti") and "not_evaluated_strategies" in note("dati incompleti")


def test_symbols_of_a_strategy_that_cannot_be_computed_are_named():
    """Invalid parameters or an unsupported type: no rows, the symbols in `unread`."""
    body = {"as_of": "x", "portfolios": [{"portfolio_id": "p1", "strategies": [
        {"ref": "STR-9", "status": "non supportata", "symbols": [],
         "unread": [{"symbol": "SPY", "held": True}, {"symbol": "QQQ", "held": False}]}]}]}
    [p] = active_signals(body, {"p1": P})["portfolios"]
    assert p["not_evaluated_strategies"] == [
        {"strategy_id": "STR-9", "status": "non supportata", "symbols": ["SPY", "QQQ"], "held": ["SPY"]}]
