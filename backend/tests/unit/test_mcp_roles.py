"""Tools per role (mcp.roles): the single source of truth is complete and coherent with
the agents' instructions and with what the agents used in the 14 days to 02/12."""

import re
from pathlib import Path

from smtrading.mcp.examples import EXAMPLES
from smtrading.mcp.roles import (
    COMMON,
    FORBIDDEN,
    NO_ROLE,
    ROLE_LABELS,
    ROLE_TOOLS,
    allowed,
    role_of,
)
from smtrading.mcp.server import build_mcp

DOCS = Path(__file__).resolve().parents[3] / "docs" / "paperclip-agents"
ROLE_DOCS = {
    "ceo": "01-ceo.md", "portfolio_manager": "02-portfolio-manager.md",
    "risk_manager": "03-risk-manager.md", "execution_supervisor": "04-execution-supervisor.md",
    "market_analyst": "05-market-analyst.md", "news_analyst": "06-news-analyst.md",
    "quant_researcher": "07-quant-researcher.md",
    "performance_auditor": "08-performance-auditor.md", "notifier": "09-notifier.md",
    "experimenter": "11-sperimentatore.md",
}
# mcp_audit_log, 14 days to 02/12: the tools each agent called (instrument.auto_add is an
# audit event, not a tool)
USED = {
    "ceo": "check_tradable get_activity_feed get_bars get_decisions get_goals get_instrument "
           "get_performance get_portfolio get_research get_risk_limits get_trading_halt "
           "list_portfolios list_research log_decision",
    "execution_supervisor": "cancel_order close_position get_activity_feed get_decisions "
           "get_instructions_appendix get_instrument get_market_status get_order "
           "get_positions get_quote get_risk_limits get_trading_halt list_orders "
           "list_portfolios log_decision place_bracket_order place_oco_order preview_order",
    "market_analyst": "get_bars get_decisions get_dividends get_earnings_calendar "
           "get_indicators get_market_status get_positions get_quote get_risk_limits "
           "get_trading_halt list_portfolios",
    "news_analyst": "get_activity_feed get_decisions get_dividends get_earnings_calendar "
           "get_market_status get_news get_positions get_quote get_triggered_alerts "
           "list_portfolios list_watchlists log_decision",
    "notifier": "get_activity_feed get_decisions get_goals get_portfolio get_risk_limits "
           "list_portfolios send_telegram",
    "performance_auditor": "get_activity_feed get_decisions get_performance get_portfolio "
           "get_quote get_transactions list_orders list_portfolios log_decision",
    "portfolio_manager": "add_to_watchlist check_tradable create_alert create_watchlist "
           "get_activity_feed get_bars get_decisions get_dividends get_earnings_calendar "
           "get_fx_rate get_goals get_indicators get_instructions_appendix get_market_status "
           "get_order get_portfolio get_positions get_quote get_risk_limits get_trading_halt "
           "get_triggered_alerts list_alerts list_orders list_portfolios list_watchlists "
           "log_decision preview_order remove_from_watchlist",
    "quant_researcher": "check_tradable get_activity_feed get_backtest get_decisions "
           "get_goals get_indicators get_instructions_appendix get_instrument "
           "get_performance get_research get_risk_limits list_backtests list_portfolios "
           "list_research log_decision preview_order run_backtest run_param_sweep "
           "run_portfolio_backtest run_walk_forward screen search_instruments",
    "risk_manager": "get_activity_feed get_decisions get_earnings_calendar get_indicators "
           "get_instructions_appendix get_instrument get_market_status get_news "
           "get_performance get_portfolio get_positions get_quote get_risk_limits "
           "get_trading_halt get_triggered_alerts list_orders list_portfolios log_decision "
           "preview_order",
}
_TOOL = re.compile(r"`([a-z]+_[a-z_]+)`")


async def _registered() -> set[str]:
    return {t.name for t in await build_mcp().list_tools()}


async def test_every_tool_has_a_place_and_every_role_tool_exists():
    names = await _registered()
    in_roles = set().union(*ROLE_TOOLS.values())
    assert names - in_roles - NO_ROLE == set(), "tools without a role: add them to mcp.roles"
    assert in_roles - names == set()
    assert set(ROLE_TOOLS) == set(ROLE_LABELS) == set(FORBIDDEN) == set(ROLE_DOCS)


def test_no_role_gets_a_forbidden_tool():
    for role, tools in ROLE_TOOLS.items():
        assert not tools & FORBIDDEN[role], (role, tools & FORBIDDEN[role])


def test_nobody_loses_a_tool_used_in_the_last_14_days():
    for role, used in USED.items():
        assert set(used.split()) <= ROLE_TOOLS[role], (role, set(used.split()) - ROLE_TOOLS[role])


async def test_the_instructions_tool_lists_are_covered():
    """Every tool named in a role's «Cosa puoi e non puoi fare» section, minus its
    «Vietato» line, is in the role."""
    names = await _registered()
    for role, doc in ROLE_DOCS.items():
        text = (DOCS / doc).read_text()
        section = text.split("## Cosa puoi e non puoi fare", 1)[1].split("\n## ", 1)[0]
        allowed_part = section.split("Vietato:", 1)[0]
        listed = {t for t in _TOOL.findall(allowed_part) if t in names}
        assert listed <= ROLE_TOOLS[role], (role, listed - ROLE_TOOLS[role])
        forbidden = {t for t in _TOOL.findall(section.split("Vietato:", 1)[1].split("\n\n")[0])
                     if t in names}
        assert forbidden <= FORBIDDEN[role], (role, forbidden - FORBIDDEN[role])


def test_common_tools_for_everyone_and_role_by_name():
    for tools in ROLE_TOOLS.values():
        assert COMMON <= tools
    assert role_of("CEO SMTrading") == "ceo" and role_of("  quant   researcher ") == (
        "quant_researcher")
    assert role_of("test-agent") is None and role_of(None) is None
    assert allowed(None, "place_order")  # an agent without a role keeps the full catalog
    assert allowed("quant_researcher", "run_backtest_batch")
    assert not allowed("ceo", "run_backtest_batch")
    assert not allowed("portfolio_manager", "place_order")
    assert role_of("Sperimentatore") == "experimenter"
    assert allowed("experimenter", "run_lab_backtest") and not allowed("experimenter", "place_order")


async def test_every_tool_has_a_correct_example():
    tools = {t.name: t.input_schema for t in await build_mcp().list_tools()}
    assert set(EXAMPLES) == set(tools), "every tool needs an example in mcp.examples"
    for name, args in EXAMPLES.items():
        props, required = tools[name]["properties"], tools[name].get("required", [])
        assert set(args) <= set(props), (name, set(args) - set(props))
        assert set(required) <= set(args), (name, set(required) - set(args))


def test_get_news_europa_roles():
    """Uso 5 (owner decisions of 11/12): read only for the News Analyst, PM, RM, Market Analyst, CEO and Quant."""
    granted = {r for r, tools in ROLE_TOOLS.items() if "get_news_europa" in tools}
    assert granted == {"news_analyst", "portfolio_manager", "risk_manager", "market_analyst", "ceo",
                       "quant_researcher"}
