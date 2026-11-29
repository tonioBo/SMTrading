"""Regression guard: the MCP tool catalog must not change with the intraday work. The agents'
sessions hold the catalog they saw, so during a live campaign no tool may appear, vanish or
change description/schema. Update FROZEN_FINGERPRINT only on purpose, with a release that
accepts the stale-catalog handling (see `smtrading.paperclip.sessions`)."""

from smtrading.mcp.catalog import catalog_fingerprint
from smtrading.mcp.server import build_mcp

FROZEN_FINGERPRINT = "8f711d808101111744ec6cd8c407de92fc9e6795f7f7a8ab0922bd477f423495"


async def test_tool_catalog_unchanged_by_intraday():
    assert await catalog_fingerprint(build_mcp()) == FROZEN_FINGERPRINT, (
        "il catalogo MCP è cambiato: durante la campagna gli strumenti non devono cambiare")
