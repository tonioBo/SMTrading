"""Tools per role: each Paperclip agent sees (tools/list) and calls only the tools of its
role (owner decision of 02/12, «Strumenti per ruolo»).

ROLE_TOOLS is the single source of truth. It was built from the agents' instructions
(docs/paperclip-agents/0x-*.md: the «Tool:» lists, minus the «Vietato» ones), plus
COMMON (what the common rules, 00-regole-comuni.md, ask every agent to read at every
cycle), plus the tools each agent used in the 14 days to 02/12 (mcp_audit_log) when its
role forbids none of them, so nobody loses a tool used today:

- CEO: get_bars, get_instrument (not in its list, not forbidden);
- Quant Researcher: preview_order (not in its list, not forbidden);
- Market Analyst, News Analyst, Notifier: get_trading_halt / get_triggered_alerts come
  with COMMON.

New tools: run_backtest_batch (Quant, by its definition: same permission as
run_backtest); get_price_history and get_ticks (the price history, 02/12) go to the roles
that read bars (PM, RM, Market Analyst, Quant; the CEO keeps get_bars only).

Luca's tools (branch legame-mercato, merged 03/12, §C23 of the instructions):
get_short_check (PM, RM), get_trend_status (PM, RM, Market Analyst, Quant),
get_target_cost_check (PM, RM, Quant), get_market_link (Market Analyst, Quant),
get_regime also to the PM (§C24, its context without the briefing),
get_decision_costs (CEO, Performance Auditor). get_bracket_odds stays with the Sestante
roles (RM, Market Analyst, Quant); get_predictions with MA, RM and PM.

The «storico dei dati» (owner decision of 04/12): _STORICO_DATI (news, macro, sentiment and
events history) to the Market Analyst and the Quant Researcher; get_news_history,
get_events_history and get_sentiment_history to the News Analyst; get_news_history and
get_events_history to the PM; get_events_history to the RM; get_macro_history to the CEO.

get_portfolio_risk (Sestante, owner decision of 05/12): PM and RM.

get_news_europa (uso 5 della scheda da 16 GB, owner decision of 11/12): News Analyst, PM, RM and Market Analyst;
also the CEO and the Quant Researcher (owner decision of 11/12, read only).

get_social_mood («umore dei social», uso 9 of the 16 GB card, approved by the owner on 11/12; read only, from
SMTrading's database): PM, RM, Market Analyst and News Analyst.

get_digest (uso 4 of the 16 GB card, 11/12: the local model's digests of the news, read instead of the raw lists):
the roles that read get_news (PM, RM, Market Analyst, News Analyst).

get_document_cards (uso 6, spec 2026-12-11-documenti-societari-design: the official documents read in full by the
local model, read only): PM, RM, Market Analyst and News Analyst.

Uso n. 8 of the 16 GB card (11/12, built off): get_call_summary (the results calls' cards, read only) to the News
Analyst, Market Analyst, PM, RM and Quant Researcher; request_call_summary (queues a call; FORBIDDEN until the owner
switches the agents' requests on) to the News Analyst and Market Analyst.

The five pieces of information of 16/12 (owner approval, smtrading.informazioni; read only): get_central_banks,
get_insider_trades and get_company_links to the PM, RM, Market Analyst and News Analyst (the roles of the other uses
of the card); get_central_banks also to the CEO and the Quant Researcher (macro context, read only).

get_active_signals (owner decision of 04-05/12, the «Segnali» computation in one call): PM,
RM, CEO and Market Analyst.

get_earnings_brief (use n. 7 of the 16 GB card, 11/12: the local model's «prima dei conti» cards, read only): the
roles that read get_earnings_calendar (PM, RM, Market Analyst, News Analyst). Each agent sees only its own portfolios'
positions and stops and its own watchlists (owner decision of 11/12).

The «Ricerca notturna» (spec 2026-12-12-ricerca-notturna-design, approved by the owner 12/12):
get_research_candidates (read only) to the CEO and the Sperimentatore; add_research_family (a family for the next
nights; writes only the Ricerca's table) to the Sperimentatore.

get_snapshot (E20 «fotografia del giro», owner 15/12): PM, RM and Execution Supervisor; each section only when the
role has the single tool it stands for.

The Sperimentatore (spec 2026-12-05-strategie-sperimentali, role «experimenter»): writes the
code of the lab strategies and proposes the Laboratorio's orders. It gets COMMON, the
Quant's read and research tools (no run_backtest & co. on the built-in types: run_walk_forward
only), the lab tools (_LAB: run_lab_backtest and run_lab_holdout are its own),
get_active_signals and preview_order; never orders (the Execution Supervisor sends them),
Telegram or the trading halt. get_lab_status also to the CEO, RM and PM; get_lab_code to the
CEO.

An agent is matched to its role by name (AGENT_ROLES, case-insensitive). An agent with
another name (the demo agent, a test agent, a new agent not yet mapped) keeps the full
catalog, as before this change; the portal shows it. Admin and portal never go through
the MCP server, so they are not concerned.

A call to a tool outside the role answers FORBIDDEN «tool not available to your role»
(audited like every call). The catalog fingerprint (`catalog.py`) covers ROLE_TOOLS too:
a change of the map refreshes the agents' Paperclip sessions like a new tool does.

Guard: tests/unit/test_mcp_roles.py (every registered tool is in some role or in
NO_ROLE; every role tool exists; no role gets a tool its instructions forbid).
"""

import time
from uuid import UUID

COMMON = frozenset({
    "get_instructions_appendix", "list_portfolios", "get_portfolio", "get_risk_limits",
    "get_goals", "get_trading_halt", "get_market_status", "get_activity_feed",
    "get_triggered_alerts", "get_decisions", "log_decision",
})

_ORDERS = frozenset({
    "place_order", "place_bracket_order", "place_oco_order", "modify_order", "cancel_order",
    "cancel_all_orders", "close_position", "close_all_positions",
})
_ALERTS = frozenset({"create_alert", "list_alerts", "delete_alert"})
_WATCH = frozenset({"list_watchlists", "create_watchlist", "add_to_watchlist",
                    "remove_from_watchlist", "delete_watchlist"})
_STORICO = frozenset({"get_price_history", "get_ticks"})
_STORICO_DATI = frozenset({"get_news_history", "get_macro_history", "get_sentiment_history",
                           "get_events_history"})
_NEUROGRAPH = frozenset({"get_forecast", "get_bracket_odds", "get_regime"})
_LAB = frozenset({"run_lab_backtest", "run_lab_holdout", "get_lab_status", "get_lab_code"})
# uso n. 8 (11/12, the 16 GB card): the results calls' cards to the analysts and deciders; the requests (off until
# the owner switches them on) to the two analysts only
_CALLS = frozenset({"get_call_summary"})
_CALL_REQUESTS = frozenset({"request_call_summary"})
_RESEARCH_RUNS = frozenset({"run_backtest", "run_walk_forward", "run_param_sweep",
                            "run_portfolio_backtest", "run_backtest_batch"})

ROLE_LABELS: dict[str, str] = {
    "ceo": "CEO",
    "portfolio_manager": "Portfolio Manager",
    "risk_manager": "Risk Manager",
    "execution_supervisor": "Execution Supervisor",
    "market_analyst": "Market Analyst",
    "news_analyst": "News Analyst",
    "quant_researcher": "Quant Researcher",
    "performance_auditor": "Performance Auditor",
    "notifier": "Notifier",
    "experimenter": "Sperimentatore",
}

_INFORMAZIONI = frozenset({"get_central_banks", "get_insider_trades", "get_company_links"})

ROLE_TOOLS: dict[str, frozenset[str]] = {
    "ceo": COMMON | {
        "get_positions", "get_performance", "get_transactions", "list_orders", "get_order",
        "get_quote", "set_trading_halt", "check_tradable", "get_research", "list_research",
        "get_backtest",
        "get_bars", "get_instrument",  # used in the 14 days to 02/12
        "get_decision_costs",
        "get_macro_history",
        "get_active_signals",
        "get_lab_status", "get_lab_code",
        "get_news_europa",  # 11/12 uso 5 (owner decision: the CEO too, read only)
        "get_research_candidates",  # 12/12 Ricerca notturna (read only)
        "get_central_banks",  # 16/12 informazioni (read only)
    },
    "portfolio_manager": COMMON | _ALERTS | _WATCH | _STORICO | _CALLS | _INFORMAZIONI | {
        "get_positions", "get_performance", "get_transactions", "list_orders", "get_order",
        "preview_order", "check_tradable", "get_quote", "get_bars", "get_indicators",
        "get_instrument", "search_instruments", "screen", "get_fx_rate", "get_fundamentals",
        "get_news", "get_earnings_calendar", "get_dividends", "get_economic_calendar",
        "get_company_filings", "get_macro", "get_sentiment", "get_news_world",
        "get_predictions", "get_earnings_brief",
        "get_short_check", "get_trend_status", "get_target_cost_check",
        "get_regime",  # §C24: the PM's context when the Market Analyst's briefing is missing
        "get_portfolio_risk",  # 05/12: the whole portfolio's daily VaR/ES and risk shares (Sestante)
        "get_news_history", "get_events_history",
        "get_news_europa",  # 11/12 uso 5: the European account's sources, translated by the local model
        "get_active_signals",
        "get_lab_status",
        "get_social_mood",
        "get_digest",
        "get_document_cards",
        "get_snapshot",  # 16/12 E20: the «fotografia del giro»
    },
    "risk_manager": COMMON | _ALERTS | _NEUROGRAPH | _STORICO | _CALLS | _INFORMAZIONI | {
        "get_positions", "list_orders", "get_order", "get_transactions", "get_performance",
        "preview_order", "get_quote", "get_bars", "get_indicators", "get_instrument",
        "get_fx_rate", "get_earnings_calendar", "get_news", "get_predictions", "get_earnings_brief",
        "get_short_check", "get_target_cost_check", "get_trend_status",
        "get_events_history",
        "get_portfolio_risk",  # 05/12: the whole portfolio's daily VaR/ES and risk shares (Sestante)
        "get_news_europa",  # 11/12 uso 5
        "get_active_signals",
        "get_lab_status",
        "get_social_mood",
        "get_digest",
        "get_document_cards",
        "get_snapshot",  # 16/12 E20
    },
    "execution_supervisor": COMMON | _ORDERS | {
        "preview_order", "get_order", "list_orders", "get_positions", "get_transactions",
        "get_quote", "get_instrument", "get_indicators",
        "get_snapshot",  # 16/12 E20
    },
    "market_analyst": COMMON | _WATCH | _NEUROGRAPH | _STORICO | _STORICO_DATI | _CALLS | _CALL_REQUESTS
    | _INFORMAZIONI | {
        "get_quote", "get_bars", "get_indicators", "get_fx_rate", "get_instrument",
        "search_instruments", "screen", "get_fundamentals", "get_earnings_calendar", "get_earnings_brief",
        "get_dividends", "get_news", "get_economic_calendar", "get_company_filings",
        "get_macro", "get_predictions", "get_positions",
        "get_trend_status", "get_market_link", "get_sentiment", "get_news_world",
        "get_active_signals",
        "check_tradable",  # §C24 systematic research: check before proposing (04/12)
        "get_news_europa",  # 11/12 uso 5
        "get_social_mood",
        "get_digest",
        "get_document_cards",
    },
    "news_analyst": COMMON | _CALLS | _CALL_REQUESTS | _INFORMAZIONI | {
        "get_news", "get_earnings_calendar", "get_earnings_brief", "get_dividends", "get_fundamentals",
        "get_news_world", "get_sentiment", "get_positions", "list_watchlists", "get_quote",
        "get_instrument", "search_instruments",
        "get_news_history", "get_events_history", "get_sentiment_history",
        "get_news_europa",  # 11/12 uso 5
        "get_social_mood",
        "get_digest",
        "get_document_cards",
    },
    "quant_researcher": COMMON | _RESEARCH_RUNS | _NEUROGRAPH | _STORICO | _STORICO_DATI | _CALLS | {
        "get_backtest", "list_backtests", "get_research", "list_research", "get_bars",
        "get_indicators", "get_quote", "get_instrument", "search_instruments", "screen",
        "get_fundamentals", "get_dividends", "get_performance", "check_tradable",
        "preview_order",  # used in the 14 days to 02/12
        "get_target_cost_check", "get_market_link", "get_trend_status",
        "get_positions",  # what a portfolio holds, for its research (04/12)
        "get_news_europa",  # 11/12 uso 5 (owner decision: the Quant Researcher too, read only)
        "get_central_banks",  # 16/12 informazioni (read only)
    },
    "performance_auditor": COMMON | {
        "get_performance", "get_positions", "get_transactions", "list_orders", "get_order",
        "get_quote", "get_fx_rate",
        "get_decision_costs",
    },
    "notifier": COMMON | {"send_telegram"},
    "experimenter": COMMON | _LAB | _NEUROGRAPH | _STORICO | _STORICO_DATI | {
        "run_walk_forward", "get_backtest", "list_backtests", "get_research", "list_research",
        "get_bars", "get_indicators", "get_quote", "get_instrument", "search_instruments",
        "screen", "get_fundamentals", "get_dividends", "get_performance", "check_tradable",
        "get_positions", "get_target_cost_check", "get_market_link", "get_trend_status",
        "get_active_signals", "preview_order",
        "get_research_candidates", "add_research_family",  # 12/12 Ricerca notturna
    },
}

# what each role's instructions forbid («Vietato»), for the guard test
FORBIDDEN: dict[str, frozenset[str]] = {
    "ceo": _ORDERS | _RESEARCH_RUNS | _ALERTS | _WATCH | {"send_telegram"},
    "portfolio_manager": _ORDERS | {"send_telegram", "run_backtest"},
    "risk_manager": _ORDERS | {"send_telegram", "run_backtest"},
    "execution_supervisor": {"send_telegram", "run_backtest", "create_alert",
                             "create_watchlist"},
    "market_analyst": _ORDERS | {"preview_order", "send_telegram", "run_backtest",
                                 "create_alert"},
    "news_analyst": _ORDERS | {"send_telegram", "run_backtest", "create_alert"},
    "quant_researcher": _ORDERS | {"send_telegram", "create_alert"},
    "performance_auditor": _ORDERS | {"send_telegram", "run_backtest", "create_alert"},
    "notifier": _ORDERS | _ALERTS | _WATCH | {"run_backtest"},
    "experimenter": _ORDERS | {"send_telegram", "set_trading_halt"},
}

# registered tools no role gets: the option tools (listed only with the options switch on,
# to an agent without a role) — which roles get them is a «decisione di Matteo attesa»
NO_ROLE: frozenset[str] = frozenset({
    "get_option_expirations", "get_option_chain", "preview_option_order", "place_option_order",
})

# the agents' names in SMTrading (lower case) -> role
AGENT_ROLES: dict[str, str] = {
    "ceo smtrading": "ceo",
    "ceo": "ceo",
    "portfolio manager": "portfolio_manager",
    "risk manager": "risk_manager",
    "execution supervisor": "execution_supervisor",
    "market analyst": "market_analyst",
    "news analyst": "news_analyst",
    "quant researcher": "quant_researcher",
    "performance auditor": "performance_auditor",
    "notifier": "notifier",
    "sperimentatore": "experimenter",
}


def role_of(agent_name: str | None) -> str | None:
    """The role of an agent by its name; None (full catalog) for any other name."""
    if not agent_name:
        return None
    return AGENT_ROLES.get(" ".join(agent_name.split()).lower())


def allowed(role: str | None, tool: str) -> bool:
    return role is None or tool in ROLE_TOOLS[role]


def roles_map() -> dict[str, list[str]]:
    """ROLE_TOOLS as sorted lists (the fingerprint and the portal)."""
    return {r: sorted(t) for r, t in sorted(ROLE_TOOLS.items())}


_TTL_S = 60.0
_names: dict[UUID, tuple[float, str | None]] = {}


async def agent_role(agent_id: UUID | None) -> str | None:
    """The role of the calling agent (its name read from the database, cached a minute);
    None without an agent, a runtime or a known role."""
    if agent_id is None:
        return None
    hit = _names.get(agent_id)
    now = time.monotonic()
    if hit is None or now - hit[0] > _TTL_S:
        from sqlalchemy import select

        from smtrading.agents.models import Agent
        from smtrading.mcp.runtime import get_runtime_or_none

        runtime = get_runtime_or_none()
        if runtime is None:
            return None
        async with runtime.sessionmaker() as s:
            name = await s.scalar(select(Agent.name).where(Agent.id == agent_id))
        hit = (now, name)
        _names[agent_id] = hit
    return role_of(hit[1])


def clear_cache() -> None:
    _names.clear()
