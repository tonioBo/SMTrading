"""The fingerprint of the MCP tool catalog: sha256 of every registered tool's name,
description and input schema, sorted by name and serialised with sorted keys (stable across
processes and registration order). A change means the agents' sessions hold a stale
catalog (see `smtrading.paperclip.sessions`). Tools only, by design: the server's
resources and prompts are not part of the fingerprint (the agents use the tools). The
tools per role (`mcp.roles`, 02/12) are part of it: an agent's catalog is the full one
filtered by its role."""

import hashlib
import json

from mcp.server.mcpserver import MCPServer
from sqlalchemy.ext.asyncio import async_sessionmaker


async def catalog_fingerprint(mcp: MCPServer, *, options_on: bool = False) -> str:
    """Over the full catalog (no agent: not filtered by role) and the tools per role
    (`mcp.roles.ROLE_TOOLS`): one fingerprint for every agent, so a change of either
    refreshes every agent's session (a role's catalog is the full one filtered by a map
    that is code too; per-role fingerprints would refresh the same sessions). The option
    tools count only with `options_on` (the options system switch): switched off, the
    catalog and its fingerprint are today's."""
    from smtrading.mcp.roles import roles_map
    from smtrading.mcp.tools_options import OPTIONS_TOOLS

    tools = sorted(
        ({"name": t.name, "description": t.description, "input_schema": t.input_schema}
         for t in await MCPServer.list_tools(mcp)
         if options_on or t.name not in OPTIONS_TOOLS),
        key=lambda t: t["name"])
    blob = json.dumps({"tools": tools, "roles": roles_map()}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


_cached: dict[bool, str] = {}


async def tool_catalog_fingerprint(options_on: bool = False) -> str:
    """The fingerprint of the SMTrading MCP server (the one the API serves), computed once
    per process and options switch state (the catalog is code: it changes only with a new
    release, or with the options switch)."""
    if options_on not in _cached:
        from smtrading.mcp.server import build_mcp  # lazy: the worker imports this module

        _cached[options_on] = await catalog_fingerprint(build_mcp(), options_on=options_on)
    return _cached[options_on]


async def current_catalog_fingerprint(sessionmaker: async_sessionmaker) -> str:
    """The fingerprint of the catalog the agents see now: with the options switch read from
    the database (switching options on or off refreshes the agents' sessions)."""
    from smtrading.options.switch import options_switch

    async with sessionmaker() as session:
        on = (await options_switch(session)).on
    return await tool_catalog_fingerprint(on)
