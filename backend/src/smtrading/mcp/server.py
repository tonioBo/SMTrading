"""The SMTrading MCP server and its ASGI endpoint (stateless streamable HTTP, JSON)."""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.mcp import (
    resources,
    tools_activity,
    tools_alerts,
    tools_backtest,
    tools_bracket,
    tools_conference_call,
    tools_datasources,
    tools_decision_costs,
    tools_digest,
    tools_docs,
    tools_documenti,
    tools_earnings_brief,
    tools_fonti_eu,
    tools_forecast,
    tools_goals,
    tools_halt,
    tools_informazioni,
    tools_lab,
    tools_market,
    tools_market_link,
    tools_options,
    tools_orders,
    tools_portfolio,
    tools_portfolio_risk,
    tools_regime,
    tools_research,
    tools_ricerca,
    tools_short,
    tools_signals,
    tools_snapshot,
    tools_storico,
    tools_storico_dati,
    tools_target_cost,
    tools_telegram,
    tools_trend,
    tools_umore,
    tools_watch,
)
from smtrading.mcp.auth import current_agent
from smtrading.mcp.roles import ROLE_LABELS, agent_role, allowed
from smtrading.mcp.runtime import get_runtime_or_none, reject_arguments, reject_error
from smtrading.mcp.tolerance import normalize

SERVER_NAME = "SMTrading"
_TOOL_MODULES = (
    tools_portfolio, tools_orders, tools_market, tools_alerts, tools_watch, tools_backtest,
    tools_research, tools_activity, tools_telegram, tools_halt, tools_goals, tools_docs, tools_forecast,
    tools_bracket, tools_regime, tools_market_link, tools_short, tools_trend, tools_decision_costs, tools_target_cost,
    tools_portfolio_risk, tools_lab, tools_umore, tools_earnings_brief, tools_conference_call,
    tools_datasources, tools_storico, tools_storico_dati, tools_fonti_eu, tools_signals, tools_options, tools_digest,
    tools_documenti, tools_ricerca, tools_snapshot, tools_informazioni, resources,
)
_OPTIONS_TOOLS = frozenset(tools_options.OPTIONS_TOOLS)
# tools whose audit row must not keep the raw arguments (also when the schema rejects them)
_AUDIT_PARAMS = {
    "send_telegram": tools_telegram.audit_params,
    "set_trading_halt": tools_halt.audit_params,
    "run_lab_backtest": tools_lab.audit_params,
}


class SMTradingServer(MCPServer):
    """MCPServer with:

    - tools per role (`mcp.roles`): an agent with a known role lists and calls only its
      role's tools; a call to another registered tool answers FORBIDDEN, audited;
    - tolerant arguments (`mcp.tolerance`): common equivalent forms rewritten before the
      schema check;
    - argument-schema failures (missing argument, wrong type) answered like every other
      tool error: INVALID_ORDER JSON with `details.field` and a correct example call,
      audited;
    - the option tools (`tools_options`) only while the options system switch is on: off
      (or without a runtime) they are not listed and a call answers like an unknown tool,
      so the switched-off catalog is today's (spec opzioni §1)."""

    async def list_tools(self):
        tools = await super().list_tools()
        if not await tools_options.options_visible():
            tools = [t for t in tools if t.name not in _OPTIONS_TOOLS]
        role = await agent_role(current_agent.get())
        return tools if role is None else [t for t in tools if allowed(role, t.name)]

    async def call_tool(self, name: str, arguments: dict[str, Any], context=None):
        reduce = _AUDIT_PARAMS.get(name)

        def audited(args: dict[str, Any]) -> dict[str, Any]:
            return reduce(args) if reduce else args

        if name in _OPTIONS_TOOLS and not await tools_options.options_visible():
            raise ToolError(f"Unknown tool: {name}")  # exactly the SDK's answer
        tool = self._tool_manager.get_tool(name)
        if tool is not None:
            agent_id = current_agent.get()
            role = await agent_role(agent_id)
            if not allowed(role, name):
                return await reject_error(name, audited(arguments), SMTError(
                    ErrorCode.FORBIDDEN,
                    f"{name} is not available to your role ({ROLE_LABELS[role]}): use only "
                    "the tools you are given (tools/list); if you need it, ask the agent "
                    "whose role has it", {"tool": name, "role": role}))
            runtime = get_runtime_or_none()
            try:
                arguments = await normalize(arguments, tool.parameters, agent_id,
                                            runtime.sessionmaker if runtime else None)
            except SMTError as e:
                return await reject_error(name, audited(arguments), e)
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as e:
            if isinstance(e, UnexpectedToolError) or not isinstance(e.__cause__, ValidationError):
                raise
            return await reject_arguments(name, audited(arguments), e.__cause__)


def build_mcp() -> MCPServer:
    mcp = SMTradingServer(SERVER_NAME)
    for module in _TOOL_MODULES:
        module.register(mcp)
    return mcp


def build_mcp_endpoint(mcp: MCPServer) -> StreamableHTTPASGIApp:
    """The raw ASGI endpoint, mounted by the API at both /mcp and /mcp/ (no redirect).

    Creates `mcp.session_manager`, whose `run()` the app lifespan must enter. Host/Origin
    (DNS-rebinding) checks are off: the server is reached as http://api:8000 inside the
    compose network and every request is bearer-authenticated by McpAuthMiddleware.
    """
    mcp.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return StreamableHTTPASGIApp(mcp.session_manager)
