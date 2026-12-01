"""Regression guard: the MCP tool catalog changes only on purpose. The agents' sessions hold
the catalog they saw, so during a live campaign no tool may appear, vanish or change
description/schema by accident. Update FROZEN_FINGERPRINT only on purpose, with a release
that accepts the stale-catalog handling (see `smtrading.paperclip.sessions`).

30/11/2026: changed on purpose for the agents' day trading (owner decision of 28/11):
`day_trade` on preview_order, place_order and place_bracket_order, `day_trading` in
get_risk_limits.

01/12/2026: changed on purpose for the free data sources, phase 1 (owner decision of 30/11,
spec 2026-12-01-smtrading-nuove-fonti-dati-design): get_economic_calendar,
get_company_filings, get_macro (read only)."""

from smtrading.mcp.catalog import catalog_fingerprint
from smtrading.mcp.server import build_mcp

FROZEN_FINGERPRINT = "0fb873530795b2b6967e7e97b91f68ddcb24b51884f5abe4befd576084ed7292"


async def test_tool_catalog_changes_only_on_purpose():
    assert await catalog_fingerprint(build_mcp()) == FROZEN_FINGERPRINT, (
        "il catalogo MCP è cambiato: aggiornare FROZEN_FINGERPRINT solo di proposito")
