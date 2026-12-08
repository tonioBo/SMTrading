"""The options MCP tools (spec opzioni §1, plan Task 12): registered, but absent from the
catalog while options are off (or without a runtime), answering like an unknown tool;
the switched-off catalog keeps FROZEN_FINGERPRINT; no role gets them («decisione di Matteo
attesa»): only an agent without a role sees them, with the switch on."""

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from test_mcp_catalog_frozen import FROZEN_FINGERPRINT

from smtrading.mcp.catalog import catalog_fingerprint
from smtrading.mcp.examples import OPTION_EXAMPLES, example_call
from smtrading.mcp.roles import NO_ROLE, ROLE_TOOLS, allowed
from smtrading.mcp.server import build_mcp
from smtrading.mcp.tools_options import OPTIONS_TOOLS


async def test_catalog_fingerprint_unchanged_when_off():
    mcp = build_mcp()
    assert await catalog_fingerprint(mcp) == FROZEN_FINGERPRINT
    assert await catalog_fingerprint(mcp, options_on=True) != FROZEN_FINGERPRINT


async def test_options_tools_unknown_when_off():
    mcp = build_mcp()
    registered = {t.name for t in await MCPServer.list_tools(mcp)}
    assert set(OPTIONS_TOOLS) <= registered
    assert not set(OPTIONS_TOOLS) & {t.name for t in await mcp.list_tools()}
    with pytest.raises(ToolError) as unknown:
        await mcp.call_tool("no_such_tool", {})
    for name in OPTIONS_TOOLS:
        with pytest.raises(ToolError) as e:
            await mcp.call_tool(name, {"underlying": "AAPL"})
        assert str(e.value) == str(unknown.value).replace("no_such_tool", name)


def test_options_tools_belong_to_no_role():
    assert set(OPTIONS_TOOLS) <= NO_ROLE
    for role, tools in ROLE_TOOLS.items():
        assert not tools & set(OPTIONS_TOOLS), role
        assert not any(allowed(role, t) for t in OPTIONS_TOOLS)
    assert all(allowed(None, t) for t in OPTIONS_TOOLS)


async def test_option_tools_have_correct_examples():
    schemas = {t.name: t.input_schema for t in await MCPServer.list_tools(build_mcp())}
    assert set(OPTION_EXAMPLES) == set(OPTIONS_TOOLS)
    for name, args in OPTION_EXAMPLES.items():
        props, required = schemas[name]["properties"], schemas[name].get("required", [])
        assert set(args) <= set(props), (name, set(args) - set(props))
        assert set(required) <= set(args), (name, set(required) - set(args))
        assert example_call(name) is not None


def test_flow_map_routes_option_tools_without_counting_them():
    from smtrading.flow.map import (
        OPTION_TOOL_DEST,
        OPTION_TOOL_FAMILY,
        TOOL_DEST,
        TOOL_FAMILY,
        destination,
        family,
    )

    assert not set(OPTIONS_TOOLS) & (set(TOOL_DEST) | set(TOOL_FAMILY))  # catalog off
    assert set(OPTION_TOOL_DEST) == set(OPTION_TOOL_FAMILY) == set(OPTIONS_TOOLS)
    assert destination("get_option_chain") == "px" and family("get_option_chain") == "market"
    assert destination("place_option_order") == "eng" and family("place_option_order") == "orders"
