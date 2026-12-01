"""Read-only tools over the free data sources (`smtrading.datasources`, spec 2026-12-01):
get_economic_calendar (ForexFactory), get_company_filings (SEC EDGAR), get_macro (FRED for
the US, the ECB for the euro area).

No portfolio permission needed and nothing is written but the connectors' health. Every
source is a connector (off → PROVIDER_UNAVAILABLE «fonte disattivata»); a source that does
not answer → PROVIDER_UNAVAILABLE with a plain Italian message. Answers carry the citations
the sources' terms require.
"""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.datasources import ecb, fred, sec_edgar
from smtrading.datasources import forexfactory as ff
from smtrading.datasources.gateway import open_source
from smtrading.mcp.runtime import ToolCtx, get_runtime, run_tool
from smtrading.mcp.tools_market import _date, _int, _invalid, _str

MAX_FILINGS = 50
MAX_FORMS = 10
REGIONS = ("us", "euro")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_FORM = re.compile(r"^[A-Z0-9 -]{1,12}(/A)?$")

CALENDAR_NOTE = ("Times in UTC and Rome time. `forecast` and `previous` as published by "
                 "ForexFactory; the actual figure is not in this calendar (read the news after "
                 "the release). The file is read at most once an hour; `stale: true` means the "
                 "last read failed and this is the previous copy.")
FILINGS_NOTE = ("`facts`: latest values from the structured data of the 10-K/10-Q filings "
                "(`quarter`: the latest 3-month period, `year`: the latest fiscal year), null for "
                "companies without US-GAAP data. Official documents: read them, they are not "
                "signals by themselves.")


def _now() -> datetime:
    return datetime.now(UTC)


def _sessionmaker():
    return get_runtime().sessionmaker


def _currencies(v: Any) -> set[str] | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if not isinstance(v, str):
        raise _invalid("currency", "currency must be a string like \"USD\" or \"USD,EUR\"")
    out = {c.strip().upper() for c in v.split(",") if c.strip()}
    if not out or any(not (_CURRENCY.match(c) or c == "ALL") for c in out):
        raise _invalid("currency", "currency: codici di tre lettere, es. \"USD\" o \"USD,EUR\"")
    return out


def _importance(v: Any) -> str:
    if v is None:
        return "low"
    if not isinstance(v, str) or v.strip().lower() not in ff.LEVELS:
        raise _invalid("min_importance", "min_importance: low, medium o high")
    return v.strip().lower()


def _week_range(start: date | None, end: date | None, now: datetime) -> tuple[date, date]:
    sunday, saturday = ff.current_week(now)
    last = saturday + timedelta(days=1)  # late Saturday in New York is Sunday in Rome
    start, end = start or sunday, end or last
    for field, d in (("from_date", start), ("to_date", end)):
        if not sunday <= d <= last:
            raise _invalid(field, f"{field}: solo la settimana in corso, dal "
                                  f"{sunday.strftime('%d/%m')} al {last.strftime('%d/%m')}")
    if start > end:
        raise _invalid("from_date", "from_date dopo to_date")
    return start, end


async def _economic_calendar(ctx: ToolCtx, currency: Any, min_importance: Any,
                             from_date: Any, to_date: Any) -> dict:
    currencies = _currencies(currency)
    level = _importance(min_importance)
    now = _now()
    start, end = _week_range(_date(from_date, "from_date"), _date(to_date, "to_date"), now)
    async with open_source(ctx.session, _sessionmaker(), ctx.redis, "forexfactory") as src:
        week = await src.week(now=now)
    events = ff.filter_events(week["events"], currencies=currencies, min_importance=level,
                              start=start, end=end)
    sunday, saturday = ff.current_week(now)
    return {"source": "ForexFactory", "week": {"from": sunday.isoformat(),
                                               "to": saturday.isoformat()},
            "fetched_at": week["fetched_at"], "stale": week["stale"], "count": len(events),
            "events": events, "note": CALENDAR_NOTE}


def _forms(v: Any) -> tuple[str, ...]:
    if v is None:
        return sec_edgar.DEFAULT_FORMS
    if not isinstance(v, list) or not v or len(v) > MAX_FORMS:
        raise _invalid("forms", f"forms: un elenco da 1 a {MAX_FORMS} tipi, es. [\"8-K\", \"10-Q\"]")
    out = []
    for f in v:
        if not isinstance(f, str) or not _FORM.match(f.strip().upper()):
            raise _invalid("forms", "forms: tipi di documento come \"8-K\", \"10-Q\", \"10-K\", \"4\"")
        out.append(f.strip().upper().removesuffix("/A"))
    return tuple(dict.fromkeys(out))


async def _company_filings(ctx: ToolCtx, symbol: Any, forms: Any, limit: Any) -> dict:
    sym = _str(symbol, "symbol").upper()
    wanted = _forms(forms)
    n = _int(limit, "limit", 20, MAX_FILINGS)
    async with open_source(ctx.session, _sessionmaker(), ctx.redis, "sec_edgar") as src:
        try:
            out = await src.company(sym, wanted, n)
        except LookupError:
            raise SMTError(ErrorCode.SYMBOL_NOT_FOUND,
                           "SEC EDGAR non conosce questo simbolo: solo società quotate negli USA",
                           {"symbol": sym}) from None
    return {"source": "SEC EDGAR", **out,
            "company_page": ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
                             f"&CIK={out['cik']:010d}"),
            "note": FILINGS_NOTE}


def _region(v: Any) -> tuple[str, ...]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return REGIONS
    if not isinstance(v, str) or v.strip().lower() not in REGIONS:
        raise _invalid("region", "region: us o euro (vuoto: entrambe)")
    return (v.strip().lower(),)


_STATUS = {"not_configured": "non configurato", "disabled": "disattivata"}


async def _section(ctx: ToolCtx, region: str) -> dict:
    name, mod, source = (("fred", fred, "FRED") if region == "us" else ("ecb", ecb, "BCE"))
    base = {"region": region, "source": source, "attribution": mod.ATTRIBUTION}
    if region == "us":
        base["excluded"] = fred.EXCLUDED_NOTE
    try:
        async with open_source(ctx.session, _sessionmaker(), ctx.redis, name) as src:
            series = await src.snapshot()
    except SMTError as e:
        if e.code != ErrorCode.PROVIDER_UNAVAILABLE:
            raise
        reason = (e.details or {}).get("reason")
        return {**base, "status": _STATUS.get(reason, "non disponibile"), "message": e.message,
                "series": [], "_error": e}
    return {**base, "status": "ok", "series": series}


async def _macro(ctx: ToolCtx, region: Any) -> dict:
    regions = _region(region)
    sections = [await _section(ctx, r) for r in regions]
    errors = [s.pop("_error") for s in sections if "_error" in s]
    if len(errors) == len(sections):
        raise errors[0]
    return {"as_of": _now(), "sections": sections,
            "note": ("Fixed list of series: latest value, its date, the previous value and the "
                     "change. Context for risk and sizing, never an order signal by itself.")}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_economic_calendar(
        currency: str | None = None, min_importance: str | None = "low",
        from_date: str | None = None, to_date: str | None = None,
    ) -> CallToolResult:
        """This week's economic calendar (ForexFactory): event, currency, time (UTC and Rome),
        importance low|medium|high (also holiday/none), forecast and previous. Filters:
        `currency` ("USD" or "USD,EUR"), `min_importance` (default low = all), `from_date` /
        `to_date` (ISO dates inside the current week). Read at most once an hour. Read only.
        PROVIDER_UNAVAILABLE when the calendar cannot be read."""
        params = {"currency": currency, "min_importance": min_importance,
                  "from_date": from_date, "to_date": to_date}
        return await run_tool("get_economic_calendar", params, lambda ctx: _economic_calendar(
            ctx, currency, min_importance, from_date, to_date))

    @mcp.tool(structured_output=False)
    async def get_company_filings(
        symbol: str, forms: list[str] | None = None, limit: int | str | None = 20,
    ) -> CallToolResult:
        """Official filings of a US-listed company from SEC EDGAR, newest first (default
        forms 8-K, 10-Q, 10-K, 4, and 20-F/6-K for foreign issuers; `limit` 1-50, default
        20): form, filed date, title, 8-K items, link. Plus key financial facts from the
        structured data: revenue, net income, diluted EPS, operating cash flow (latest
        quarter and fiscal year), assets, liabilities, equity, cash, long-term debt, shares
        outstanding. Read only. SYMBOL_NOT_FOUND for non-US symbols; PROVIDER_UNAVAILABLE
        when EDGAR does not answer."""
        params = {"symbol": symbol, "forms": forms, "limit": limit}
        return await run_tool("get_company_filings", params,
                              lambda ctx: _company_filings(ctx, symbol, forms, limit))

    @mcp.tool(structured_output=False)
    async def get_macro(region: str | None = None) -> CallToolResult:
        """Macro picture from a fixed list of series, each with latest value, date, previous
        value and change. `region` us (FRED: Fed funds, Treasury 2y/10y and curve slope,
        10y breakeven inflation, CPI and core CPI on a year, unemployment, payrolls, jobless
        claims, St. Louis Fed financial stress), euro (ECB: key rates, €STR, AAA curve 2y/10y,
        10y yields of DE/IT/FR/ES and spreads vs DE, HICP and core); omitted: both, as
        `sections` with a `status` each (the US part needs the FRED key: «non configurato»
        otherwise). Carries the sources' required attributions. Read only."""
        return await run_tool("get_macro", {"region": region}, lambda ctx: _macro(ctx, region))
