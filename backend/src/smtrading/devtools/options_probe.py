"""Read-only probe of Alpaca's options APIs (plan 2026-12-08-opzioni, Task 0).

Uses the keys of the enabled `alpaca_paper` broker link (never printed), only GET requests,
never an order. Prints a JSON summary: field names, sample values, counts, latencies; the
account's identifiers are left out.

    uv run python -m smtrading.devtools.options_probe            # inside the api container
"""

import asyncio
import json
import time
from datetime import date, timedelta

import httpx
from sqlalchemy import select

import smtrading.models  # noqa: F401  (complete mapper registry)
from smtrading.brokers.alpaca_paper import AlpacaPaperAdapter
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.service import get_link_config
from smtrading.common.db import get_sessionmaker
from smtrading.marketdata.providers.alpaca import BASE_URL as DATA_URL

ACCOUNT_FIELDS = ("status", "currency", "multiplier", "shorting_enabled", "pattern_day_trader",
                  "options_approved_level", "options_trading_level", "options_buying_power",
                  "account_blocked", "trading_blocked")
UNDERLYINGS = ("AAPL", "SPY")


async def _get(http: httpx.AsyncClient, url: str, headers: dict, params: dict | None = None):
    t0 = time.monotonic()
    resp = await http.get(url, headers=headers, params=params or {}, timeout=20)
    ms = round((time.monotonic() - t0) * 1000)
    try:
        body = resp.json()
    except ValueError:
        body = resp.text[:300]
    return resp.status_code, ms, body


def _shape(obj, depth: int = 0):
    if isinstance(obj, dict):
        return {k: _shape(v, depth + 1) if depth < 2 else type(v).__name__ for k, v in obj.items()}
    if isinstance(obj, list):
        return [_shape(obj[0], depth + 1)] if obj else []
    return obj


async def main() -> None:
    maker = get_sessionmaker()
    async with maker() as session:
        link = await session.scalar(select(BrokerLink).where(
            BrokerLink.kind == "alpaca_paper", BrokerLink.enabled.is_(True)))
        if link is None:
            raise SystemExit("no enabled alpaca_paper link")
        config = await get_link_config(session, link.id)
    headers = {"APCA-API-KEY-ID": str(config.get("key_id", "")),
               "APCA-API-SECRET-KEY": str(config.get("secret_key", ""))}
    trade = AlpacaPaperAdapter.BASE_URL.rstrip("/")
    out: dict = {"trading_base": trade, "data_base": DATA_URL}
    today = date.today()
    async with httpx.AsyncClient() as http:
        st, ms, acc = await _get(http, f"{trade}/v2/account", headers)
        out["account"] = {"status": st, "ms": ms,
                          **({k: acc.get(k) for k in ACCOUNT_FIELDS} if isinstance(acc, dict) else {})}

        contracts: dict = {}
        for u in UNDERLYINGS:
            st, ms, body = await _get(http, f"{trade}/v2/options/contracts", headers, {
                "underlying_symbols": u, "expiration_date_gte": str(today + timedelta(days=7)),
                "expiration_date_lte": str(today + timedelta(days=45)), "limit": 1000,
                "show_deliverables": "true"})
            rows = body.get("option_contracts", []) if isinstance(body, dict) else []
            contracts[u] = rows
            out[f"contracts_{u}"] = {
                "status": st, "ms": ms, "count": len(rows),
                "next_page_token": bool(isinstance(body, dict) and body.get("next_page_token")),
                "expiries": sorted({r.get("expiration_date") for r in rows})[:8],
                "roots": sorted({r.get("root_symbol") for r in rows}),
                "sizes": sorted({str(r.get("size")) for r in rows}),
                "multipliers": sorted({str(r.get("multiplier")) for r in rows}),
                "styles": sorted({str(r.get("style")) for r in rows}),
                "sample": rows[0] if rows else body}
        # one contract by symbol
        sample = contracts["AAPL"][len(contracts["AAPL"]) // 2] if contracts["AAPL"] else None
        if sample:
            st, ms, body = await _get(http, f"{trade}/v2/options/contracts/{sample['symbol']}", headers)
            out["contract_by_symbol"] = {"status": st, "ms": ms, "shape": _shape(body)}
        # an adjusted contract (root other than the underlying), searched on a few names
        adj = None
        for u in ("AAPL", "TSLA", "NVDA", "GOOGL", "AMZN", "WMT", "AVGO"):
            st, ms, body = await _get(http, f"{trade}/v2/options/contracts", headers, {
                "underlying_symbols": u, "limit": 1000, "show_deliverables": "true",
                "expiration_date_gte": str(today)})
            rows = body.get("option_contracts", []) if isinstance(body, dict) else []
            adj = next((r for r in rows if r.get("root_symbol") != r.get("underlying_symbol")), None)
            if adj:
                break
        out["adjusted_contract"] = adj

        for feed in ("indicative", "opra"):
            st, ms, body = await _get(http, f"{DATA_URL}/v1beta1/options/snapshots/AAPL", headers, {
                "feed": feed, "limit": 1000,
                "expiration_date_gte": str(today + timedelta(days=7)),
                "expiration_date_lte": str(today + timedelta(days=45))})
            snaps = body.get("snapshots", {}) if isinstance(body, dict) else {}
            first = next(iter(snaps.items()), (None, None))
            with_greeks = sum(1 for s in snaps.values() if s.get("greeks"))
            with_iv = sum(1 for s in snaps.values() if s.get("impliedVolatility") is not None)
            out[f"snapshots_{feed}"] = {
                "status": st, "ms": ms, "count": len(snaps), "with_greeks": with_greeks,
                "with_iv": with_iv,
                "next_page_token": bool(isinstance(body, dict) and body.get("next_page_token")),
                "sample": first if first[0] else body}

        syms = [r["symbol"] for r in contracts["SPY"][:100]]
        if syms:
            for path in ("quotes/latest", "trades/latest"):
                st, ms, body = await _get(http, f"{DATA_URL}/v1beta1/options/{path}", headers,
                                          {"symbols": ",".join(syms), "feed": "indicative"})
                key = "quotes" if path.startswith("quotes") else "trades"
                got = body.get(key, {}) if isinstance(body, dict) else {}
                out[f"{key}_latest_100"] = {"status": st, "ms": ms, "asked": len(syms),
                                            "got": len(got),
                                            "sample": next(iter(got.items()), body)}

        st, ms, body = await _get(http, f"{trade}/v2/account/activities", headers, {
            "activity_types": "OPEXP,OPASN,OPEXC,OPTRD", "page_size": 5})
        out["option_activities"] = {"status": st, "ms": ms,
                                    "body": body if not isinstance(body, list) else
                                    {"count": len(body), "shape": _shape(body)}}
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
