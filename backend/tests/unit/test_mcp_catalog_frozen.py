"""Regression guard: the MCP tool catalog changes only on purpose. The agents' sessions hold
the catalog they saw, so during a live campaign no tool may appear, vanish or change
description/schema by accident. Update FROZEN_FINGERPRINT only on purpose, with a release
that accepts the stale-catalog handling (see `smtrading.paperclip.sessions`).

30/11/2026: changed on purpose for the agents' day trading (owner decision of 28/11):
`day_trade` on preview_order, place_order and place_bracket_order, `day_trading` in
get_risk_limits."""

from smtrading.mcp.catalog import catalog_fingerprint
from smtrading.mcp.server import build_mcp

FROZEN_FINGERPRINT = "64e05f3fb0fe4b80a529dcd1b3ef10b55caebb05130199556c52aa51dc9c0083"


async def test_tool_catalog_changes_only_on_purpose():
    assert await catalog_fingerprint(build_mcp()) == FROZEN_FINGERPRINT, (
        "il catalogo MCP è cambiato: aggiornare FROZEN_FINGERPRINT solo di proposito")
