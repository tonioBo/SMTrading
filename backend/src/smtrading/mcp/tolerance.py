"""Tolerant arguments (owner decision of 02/12, «Strumenti più tolleranti»): common
equivalent forms the agents write are turned into the tool's own form before the
argument schema is checked, driven by the tool's input schema (no tool is special-cased
here):

- `symbol` where the tool takes `symbols` (a list): [symbol]; `symbols` with one symbol
  where the tool takes `symbol`: that symbol (several: INVALID_ORDER, one call each);
- a string where only a list is accepted: split on commas ("AAPL, MSFT");
- `portfolio` / `portfolio_code` where the tool takes `portfolio_id`;
- a portfolio code (AGG, case-insensitive) or the exact portfolio name in `portfolio_id`:
  the id of the agent's own portfolio with that code, only when exactly one matches
  (register row #16); anything else that is not a UUID is refused with the agent's
  portfolios listed (code = id).

Numbers written as strings, case-insensitive enums and indicator shapes are handled where
they are parsed (`dto.parse_decimal` / `parse_enum`, `tools_market._specs`). Risk checks
and order validation are untouched: only the spelling of the arguments changes, an
ambiguous value is refused.
"""

import uuid
from typing import Any

from sqlalchemy import select

from smtrading.agents.models import AgentPortfolio
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.portfolios.models import Portfolio, PortfolioStatus

_PORTFOLIO_ALIASES = ("portfolio", "portfolio_code")


def _types(prop: dict) -> set[str]:
    out = {prop["type"]} if isinstance(prop.get("type"), str) else set()
    for alt in prop.get("anyOf", []) or []:
        if isinstance(alt, dict) and isinstance(alt.get("type"), str):
            out.add(alt["type"])
    return out


def reshape(arguments: dict[str, Any], schema: dict | None) -> dict[str, Any]:
    """The schema-driven renames and wraps (pure)."""
    props: dict = (schema or {}).get("properties") or {}
    args = dict(arguments)
    if "symbols" in props and "symbol" not in props and "symbol" in args \
            and "symbols" not in args:
        v = args.pop("symbol")
        args["symbols"] = [v] if isinstance(v, str) else v
    if "symbol" in props and "symbols" not in props and "symbols" in args \
            and "symbol" not in args:
        v = args.pop("symbols")
        if isinstance(v, list) and len(v) == 1:
            v = v[0]
        elif isinstance(v, list):
            raise SMTError(ErrorCode.INVALID_ORDER,
                           "symbol takes one symbol: this tool works on one symbol per call "
                           f"(got {len(v)}); call it once for each",
                           {"field": "symbol"})
        args["symbol"] = v
    if "portfolio_id" in props and "portfolio_id" not in args:
        for alias in _PORTFOLIO_ALIASES:
            if alias in args and alias not in props:
                args["portfolio_id"] = args.pop(alias)
                break
    for name, value in list(args.items()):
        prop = props.get(name)
        if isinstance(value, str) and prop is not None:
            types = _types(prop)
            if "array" in types and "string" not in types:
                args[name] = [s.strip() for s in value.split(",") if s.strip()]
    return args


def _is_uuid(v: str) -> bool:
    try:
        uuid.UUID(v.strip())
    except ValueError:
        return False
    return True


async def resolve_portfolio(session, agent_id: uuid.UUID, value: str) -> str:
    """The id of the agent's portfolio whose code (case-insensitive) or name is `value`;
    INVALID_ORDER (field portfolio_id) listing the agent's portfolios otherwise."""
    rows = (await session.execute(
        select(Portfolio.id, Portfolio.code, Portfolio.name)
        .join(AgentPortfolio, AgentPortfolio.portfolio_id == Portfolio.id)
        .where(AgentPortfolio.agent_id == agent_id,
               Portfolio.status != PortfolioStatus.archived)
        .order_by(Portfolio.code, Portfolio.name))).all()
    want = value.strip().lower()
    hits = [r for r in rows if (r.code or "").lower() == want]
    if not hits:
        hits = [r for r in rows if r.name.strip().lower() == want]
    if len(hits) == 1:
        return str(hits[0].id)
    mine = [{"code": r.code, "portfolio_id": str(r.id)} for r in rows]
    listed = ", ".join(f"{r.code or '(no code)'} = {r.id}" for r in rows) or "none"
    why = ("matches more than one of your portfolios" if hits
           else "is neither a UUID nor the code of one of your portfolios")
    raise SMTError(ErrorCode.INVALID_ORDER,
                   f"portfolio_id {value!r} {why}: use the id or the code from "
                   f"list_portfolios (your portfolios: {listed})",
                   {"field": "portfolio_id", "your_portfolios": mine})


async def normalize(arguments: dict[str, Any], schema: dict | None,
                    agent_id: uuid.UUID | None, sessionmaker) -> dict[str, Any]:
    """`reshape`, then a portfolio code in portfolio_id resolved for the calling agent."""
    args = reshape(arguments, schema)
    pid = args.get("portfolio_id")
    props = (schema or {}).get("properties") or {}
    if ("portfolio_id" in props and isinstance(pid, str) and pid.strip()
            and not _is_uuid(pid) and agent_id is not None and sessionmaker is not None):
        async with sessionmaker() as session:
            args["portfolio_id"] = await resolve_portfolio(session, agent_id, pid)
    return args


__all__ = ["normalize", "reshape", "resolve_portfolio"]

