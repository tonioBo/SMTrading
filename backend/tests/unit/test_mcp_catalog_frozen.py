"""Regression guard: the MCP tool catalog changes only on purpose. The agents' sessions hold
the catalog they saw, so during a live campaign no tool may appear, vanish or change
description/schema by accident. Update FROZEN_FINGERPRINT only on purpose, with a release
that accepts the stale-catalog handling (see `smtrading.paperclip.sessions`).

30/11/2026: changed on purpose for the agents' day trading (owner decision of 28/11):
`day_trade` on preview_order, place_order and place_bracket_order, `day_trading` in
get_risk_limits.

01/12/2026: changed on purpose for the free data sources, phase 1 (owner decision of 30/11,
spec 2026-12-01-smtrading-nuove-fonti-dati-design): get_economic_calendar,
get_company_filings, get_macro (read only).

01/12/2026: changed on purpose for intraday strategy research: `close_at_session_end` on
run_backtest, run_walk_forward, run_param_sweep and run_portfolio_backtest (positions
closed before the session end, as SMTrading does live for intraday portfolios).

01/12/2026: changed on purpose for the free data sources, phases 2 and 3 (same spec):
get_sentiment and get_news_world (read only), get_macro's euro part with Eurostat.

Branch legame-mercato (asked by Luca on 01/12/2026, to be merged only with the owners' yes): get_market_link, from
Neurograph (read only)."""

from smtrading.mcp.catalog import catalog_fingerprint
from smtrading.mcp.server import build_mcp

FROZEN_FINGERPRINT = "65d58635882bf3c079bd8c0513a9343ba60ea9f3eb12e292b9e4c42b2c1c7356"


async def test_tool_catalog_changes_only_on_purpose():
    assert await catalog_fingerprint(build_mcp()) == FROZEN_FINGERPRINT, (
        "il catalogo MCP è cambiato: aggiornare FROZEN_FINGERPRINT solo di proposito")
