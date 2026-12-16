"""A correct example call per MCP tool, added to every INVALID_* error the agents get
(`with_example`): the error says which field and why, the example shows the right form.

Placeholders in angle brackets stand for values the agent reads elsewhere (an id from
list_portfolios, an order id from list_orders...). Guard: tests/unit/test_mcp_examples.py
(every registered tool has an example; its arguments are the tool's own, the required ones
included)."""

import json
from typing import Any

PID = "<portfolio_id or portfolio code from list_portfolios>"

EXAMPLES: dict[str, dict[str, Any]] = {
    # portfolios
    "list_portfolios": {},
    "get_portfolio": {"portfolio_id": PID},
    "get_positions": {"portfolio_id": PID},
    "get_risk_limits": {"portfolio_id": PID},
    "get_performance": {"portfolio_id": PID, "period": "1m"},
    "get_transactions": {"portfolio_id": PID, "limit": 50},
    "get_goals": {},
    # orders
    "check_tradable": {"portfolio_id": PID, "symbols": ["AAPL", "MSFT"]},
    "preview_order": {"portfolio_id": PID, "symbol": "AAPL", "side": "buy", "type": "limit",
                      "qty": "2", "limit_price": "230.50"},
    "place_order": {"portfolio_id": PID, "symbol": "AAPL", "side": "sell", "type": "limit",
                    "qty": "1", "limit_price": "240", "tif": "gtc"},
    "place_bracket_order": {"portfolio_id": PID, "symbol": "AAPL", "side": "buy",
                            "type": "limit", "qty": "2", "limit_price": "230.50",
                            "stop_loss": "222", "take_profit": "245", "tif": "gtc",
                            "valid_until": "close"},
    "place_oco_order": {"portfolio_id": PID, "symbol": "AAPL", "side": "sell", "qty": "2",
                        "a": {"type": "limit", "limit_price": "245"},
                        "b": {"type": "stop", "stop_price": "222"}},
    "modify_order": {"order_id": "<order id from list_orders>", "limit_price": "231"},
    "cancel_order": {"order_id": "<order id from list_orders>"},
    "cancel_all_orders": {"portfolio_id": PID},
    "close_position": {"portfolio_id": PID, "symbol": "AAPL"},
    "close_all_positions": {"portfolio_id": PID},
    "get_order": {"order_id": "<order id from list_orders>"},
    "list_orders": {"portfolio_id": PID, "status": ["open"], "limit": 50},
    # market data
    "search_instruments": {"query": "apple", "limit": 10},
    "get_instrument": {"symbol": "AAPL"},
    "get_quote": {"symbols": ["AAPL", "MSFT"]},
    "get_bars": {"symbol": "AAPL", "timeframe": "1d", "limit": 200},
    "get_market_status": {"market": "NASDAQ"},
    "get_indicators": {"symbol": "AAPL", "timeframe": "1d", "lookback": 100,
                       "indicators": [{"name": "rsi", "params": {"period": 14}},
                                      {"name": "sma", "params": {"period": 200}}]},
    "get_fx_rate": {"base": "EUR", "quote": "USD"},
    "get_news": {"symbols": ["AAPL"], "limit": 10, "solo_gravi": False},
    "get_digest": {"symbols": ["AAPL", "ENI.MI"], "finestra": "intraday"},
    "get_fundamentals": {"symbol": "AAPL"},
    "get_earnings_calendar": {"from_date": "2026-12-01", "to_date": "2026-12-31",
                              "symbols": ["AAPL"]},
    "get_dividends": {"symbol": "AAPL"},
    "get_earnings_brief": {"symbol": "AAPL"},
    "screen": {"asset_class": "us_equity", "min_market_cap": "10000000000", "limit": 25},
    "get_price_history": {"symbol": "AAPL", "timeframe": "1d", "limit": 500},
    "get_ticks": {"symbol": "AAPL", "limit": 100},
    # the kept news and data (storico dei dati)
    "get_news_history": {"symbol": "AAPL", "since": "2026-12-01", "limit": 20, "solo_gravi": True},
    "get_news_europa": {"symbol": "ENEL.MI", "language": "it", "since": "2026-12-01", "limit": 20},
    "get_macro_history": {"series": "DGS10,IT_DE_10Y", "since": "2025-01-01"},
    "get_sentiment_history": {"series": "fear_greed", "since": "2026-11-01"},
    "get_events_history": {"kind": "macro", "currency": "USD", "min_importance": "high"},
    # free data sources
    "get_economic_calendar": {"currency": "USD", "min_importance": "high"},
    "get_company_filings": {"symbol": "AAPL", "limit": 10},
    "get_document_cards": {"symbol": "AAPL", "since": "2026-11-01", "limit": 10},
    "get_macro": {"region": "us"},
    "get_sentiment": {"symbol": "AAPL"},
    "get_news_world": {"query": "Federal Reserve", "days": 3},
    "get_predictions": {"topic": "fed rates"},
    # Sestante
    "get_forecast": {"symbol": "AAPL", "timeframe": "1d"},
    "get_bracket_odds": {"symbol": "AAPL", "side": "buy", "stop": "222", "target": "245"},
    "get_regime": {"symbol": "SPY", "timeframe": "1d"},
    "get_market_link": {"symbol": "AAPL", "index_move_pct": -2},
    "get_short_check": {"symbol": "AAPL"},
    "get_trend_status": {"symbol": "AAPL"},
    "get_social_mood": {"symbol": "AAPL", "days": 7},
    "get_central_banks": {"days": 14, "bank": "fed"},
    "get_insider_trades": {"symbol": "AAPL", "days": 90},
    "get_company_links": {"symbol": "AAPL"},
    "get_call_summary": {"symbol": "AAPL"},
    "request_call_summary": {"symbol": "AAPL", "transcript_url": "https://www.sec.gov/Archives/edgar/data/320193/x/ex99.htm"},
    "get_portfolio_risk": {"portfolio_id": PID},
    "get_active_signals": {"portfolio_id": PID},
    "get_snapshot": {},  # E20: every portfolio of the agent; {"portfolio_id": PID} for one
    # costs
    "get_decision_costs": {"days": 30},
    "get_target_cost_check": {"symbol": "AAPL", "broker": "alpaca", "target_pct": 3, "stop_pct": 1.5},
    # alerts and watchlists
    "create_alert": {"symbol": "AAPL", "condition": "price_below", "value": "220"},
    "list_alerts": {},
    "delete_alert": {"alert_id": "<alert id from list_alerts>"},
    "get_triggered_alerts": {"limit": 50},
    "list_watchlists": {},
    "create_watchlist": {"name": "candidati"},
    "add_to_watchlist": {"watchlist_id": "<watchlist id>", "symbols": ["AAPL"]},
    "remove_from_watchlist": {"watchlist_id": "<watchlist id>", "symbols": ["AAPL"]},
    "delete_watchlist": {"watchlist_id": "<watchlist id>"},
    # backtests and research
    "run_backtest": {"strategy": "rsi_reversion", "symbols": ["AAPL"],
                     "from_date": "2023-12-01", "to_date": "2026-11-30",
                     "params": {"period": 3, "buy_below": 20, "sell_above": 70},
                     "initial_cash": "10000"},
    "get_backtest": {"backtest_id": "<backtest_id from run_backtest>"},
    "list_backtests": {"status": "completed", "limit": 20},
    "run_walk_forward": {"strategy": "sma_cross", "symbols": ["AAPL"],
                         "from_date": "2023-12-01", "to_date": "2026-11-30",
                         "grid": {"fast": [10, 20], "slow": [50, 100]}, "windows": 5},
    "run_param_sweep": {"strategy": "rsi_reversion", "symbols": ["AAPL", "MSFT"],
                        "from_date": "2023-12-01", "to_date": "2026-11-30",
                        "grid": {"period": [2, 3, 4], "buy_below": [10, 20, 30]},
                        "sort": "robust"},
    "run_portfolio_backtest": {"sleeves": [{"strategy": "momentum",
                                            "params": {"lookback": 63},
                                            "symbols": ["AAPL", "MSFT", "NVDA"]}],
                               "from_date": "2023-12-01", "to_date": "2026-11-30",
                               "sizing": {"risk_pct": 1, "stop_pct": 5}},
    "run_backtest_batch": {"strategy": "rsi_reversion", "symbols": ["AAPL", "MSFT"],
                           "grid": {"period": [2, 3], "buy_below": [10, 20]},
                           "from_date": "2023-12-01", "to_date": "2026-11-30"},
    "run_lab_backtest": {"code": "def signals(data):\n    ...",
                         "universe": ["AAPL", "MSFT"],
                         "description": "Compra dopo tre chiusure in calo, vende sopra il massimo di ieri",
                         "from_date": "2020-01-02", "to_date": "2025-11-28",
                         "sets": ["bars_1d"], "warmup_days": 20},
    "run_lab_holdout": {"lab_ref": "<lab_ref from run_lab_backtest>"},
    "get_lab_status": {"lab_ref": "<lab_ref from run_lab_backtest>"},
    "get_lab_code": {"lab_ref": "<lab_ref from run_lab_backtest>"},
    "get_research_candidates": {"stato": "proposta"},
    "add_research_family": {"strategia": "combinata", "simboli": ["AAPL", "MSFT"], "entrata": "rsi",
                            "uscita": "media", "filtro": "trend", "nota": "rimbalzi brevi nel trend"},
    "get_research": {"research_id": "<research_id from run_*>"},
    "list_research": {"kind": "param_sweep", "limit": 20},
    # decisions, activity, halt, instructions, messages
    "log_decision": {"kind": "other", "summary": "Uscita AAPL su GIO: RSI sopra 60",
                     "portfolio_id": PID, "symbols": ["AAPL"]},
    "get_decisions": {"portfolio_id": PID, "limit": 50},
    "get_activity_feed": {"after_id": 0, "limit": 50},
    "set_trading_halt": {"active": True, "reason": "mercato in caduta", "scope": "global"},
    "get_trading_halt": {"portfolio_id": PID},
    "get_instructions_appendix": {"section": "C8"},
    "send_telegram": {"text": "Riepilogo pronto", "level": "info"},
}

# the option tools (mcp.tools_options): apart, as they are listed only with options on
OCC = "<OCC symbol from get_option_chain, e.g. AAPL270115C00200000>"
OPTION_EXAMPLES: dict[str, dict[str, Any]] = {
    "get_option_expirations": {"underlying": "AAPL"},
    "get_option_chain": {"underlying": "AAPL", "expiry": "2027-01-15", "right": "call",
                         "strikes_around": 10},
    "preview_option_order": {"portfolio_id": PID, "symbol": OCC, "contracts": 1,
                             "action": "buy_to_open", "limit_price": "4.20"},
    "place_option_order": {"portfolio_id": PID, "symbol": OCC, "contracts": 1,
                           "action": "buy_to_open", "limit_price": "4.20"},
}


def _example(tool: str) -> dict[str, Any] | None:
    return EXAMPLES.get(tool, OPTION_EXAMPLES.get(tool))


def example_call(tool: str) -> str | None:
    """`tool {json}` for the error text, None for a tool without an example."""
    args = _example(tool)
    if args is None:
        return None
    return f"{tool} {json.dumps(args, ensure_ascii=False)}"


def with_example(tool: str, message: str, details: dict | None) -> tuple[str, dict]:
    """An INVALID_* error with the tool's correct example call (message and
    details.example); the message already names the field and why."""
    call = example_call(tool)
    details = dict(details or {})
    if call is None or "example" in details:
        return message, details
    details["example"] = {"tool": tool, "arguments": _example(tool)}
    return f"{message}. Example of a correct call: {call}", details
