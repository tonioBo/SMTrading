"""Option chains and expirations (spec opzioni §2), only on request (portal, agent),
never in a loop.

- `expirations`: the contracts list of the underlying (calls only, strikes within ±20 % of
  the price, the next 180 days), once per underlying and day (Redis, 12 h);
- `chain`: the snapshots of one expiry (60 s), the `strikes_around` strikes on each side of
  the price, plus the contracts' open interest (12 h). Greeks and IV missing at Alpaca
  are computed (Black-Scholes, `greeks_source = "calcolate"`): shown only, never executed.

Every Alpaca request takes a token of the `alpaca_options` rate limiter and counts
against its quota, like the router's calls. Refused (no call) with the system switch off
(`OPTIONS_DISABLED`) or the connector off.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.connectors.models import Connector
from smtrading.engine.quotesource import QuoteSource
from smtrading.marketdata import quota
from smtrading.marketdata.providers.alpaca_options import (
    DEFAULT_FEED,
    AlpacaOptionsProvider,
    OptionsFeedRefused,
)
from smtrading.marketdata.ratelimit import acquire
from smtrading.mcp.dto import to_jsonable
from smtrading.options.contracts import connector_keys
from smtrading.options.greeks import bs_greeks, implied_vol, intrinsic
from smtrading.options.switch import OFF_REASON, options_switch

PROVIDER = "alpaca_options"
EXPIRATIONS_TTL_S = 12 * 3600
CONTRACTS_TTL_S = 12 * 3600
CHAIN_TTL_S = 60
EXPIRATIONS_DAYS = 180
STRIKE_BAND = Decimal("0.2")
RISK_FREE_RATE = Decimal("0.04")  # Black-Scholes fallback only (display)
MAX_STRIKES_AROUND = 50


@dataclass
class ChainCtx:
    session: AsyncSession
    redis: Any
    http: httpx.AsyncClient
    quotes: QuoteSource  # the underlying's price
    now: datetime | None = None
    cache_prefix: str = ""

    def at(self) -> datetime:
        return self.now or datetime.now(UTC)


def _ny_today(now: datetime) -> date:
    from zoneinfo import ZoneInfo

    return now.astimezone(ZoneInfo("America/New_York")).date()


async def _provider(ctx: ChainCtx) -> tuple[AlpacaOptionsProvider, int]:
    if not (await options_switch(ctx.session)).on:
        raise SMTError(ErrorCode.OPTIONS_DISABLED, OFF_REASON, {})
    conn = await ctx.session.get(Connector, PROVIDER)
    if conn is None or not conn.enabled:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       "dati delle opzioni non disponibili: connettore alpaca_options spento",
                       {"provider": PROVIDER})
    rate = conn.rate_limit_per_min or AlpacaOptionsProvider.default_rate_limit_per_min
    provider = AlpacaOptionsProvider(await connector_keys(ctx.session), ctx.http)

    async def gate() -> None:
        if not await acquire(ctx.redis, PROVIDER, rate):
            raise SMTError(ErrorCode.RATE_LIMITED,
                           "troppe richieste di dati delle opzioni: riprova tra un minuto",
                           {"provider": PROVIDER})
        await quota.count(ctx.redis, PROVIDER, 1)

    provider.before_request = gate
    return provider, rate


async def _cached(ctx: ChainCtx, key: str, ttl: int, build) -> Any:
    full = f"{ctx.cache_prefix}{key}"
    hit = await ctx.redis.get(full)
    if hit is not None:
        return json.loads(hit)
    value = await build()
    await ctx.redis.set(full, json.dumps(value), ex=ttl)
    return value


async def _spot(ctx: ChainCtx, underlying: str) -> Decimal | None:
    try:
        q = (await ctx.quotes.get_quotes([underlying])).get(underlying)
    except SMTError:
        return None
    if q is None:
        return None
    if q.bid and q.ask:
        return (q.bid + q.ask) / 2
    return q.last


async def _call(fn):
    try:
        return await fn()
    except OptionsFeedRefused as e:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, str(e), {"provider": PROVIDER}) from None
    except httpx.HTTPError as e:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       f"dati delle opzioni non raggiungibili ({type(e).__name__})",
                       {"provider": PROVIDER}) from None
    except RuntimeError as e:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, str(e), {"provider": PROVIDER}) from None


async def expirations(ctx: ChainCtx, underlying: str) -> list[dict]:
    """[{date, dte}] of the next EXPIRATIONS_DAYS days, nearest first."""
    underlying = underlying.strip().upper()
    provider, _ = await _provider(ctx)
    today = _ny_today(ctx.at())

    async def build() -> list[dict]:
        spot = await _spot(ctx, underlying)
        band = {} if spot is None else {"strike_gte": (spot * (1 - STRIKE_BAND)).quantize(Decimal(1)),
                                        "strike_lte": (spot * (1 + STRIKE_BAND)).quantize(Decimal(1))}
        rows = await _call(lambda: provider.list_contracts(
            underlying, expiry_gte=today, expiry_lte=today + timedelta(days=EXPIRATIONS_DAYS),
            right="call", **band))
        days = sorted({r.expiry for r in rows if r.expiry >= today})
        return [{"date": d.isoformat(), "dte": (d - today).days} for d in days]

    return await _cached(ctx, f"opt:exp:{underlying}:{today.isoformat()}", EXPIRATIONS_TTL_S,
                         build)


def _pct(spread: Decimal, mid: Decimal) -> Decimal | None:
    return (spread / mid * 100).quantize(Decimal("0.01")) if mid > 0 else None


def _side(snap, contract: dict | None, *, right: str, strike: Decimal, spot: Decimal | None,
          years: Decimal, feed: str) -> dict:
    mid = spread_pct = None
    if snap.bid is not None and snap.ask is not None:
        mid = ((snap.bid + snap.ask) / 2).normalize()
        spread_pct = _pct(snap.ask - snap.bid, mid)
    iv, greeks, source = snap.iv, {k: getattr(snap, k) for k in
                                   ("delta", "gamma", "theta", "vega", "rho")}, "alpaca"
    if (greeks["delta"] is None or iv is None) and spot is not None and years > 0:
        price = mid if mid is not None else snap.last
        iv = iv if iv is not None else (implied_vol(price, spot, strike, years, RISK_FREE_RATE,
                                                    right) if price else None)
        if iv is not None:
            g = bs_greeks(spot, strike, years, RISK_FREE_RATE, iv, right)
            greeks = {"delta": g.delta, "gamma": g.gamma, "theta": g.theta, "vega": g.vega,
                      "rho": g.rho}
            source = "calcolate"
        else:
            source = None
    return to_jsonable({
        "symbol": snap.symbol, "bid": snap.bid, "ask": snap.ask, "mid": mid,
        "spread_pct": spread_pct, "last": snap.last, "iv": iv, **greeks,
        "greeks_source": source,
        "open_interest": (contract or {}).get("open_interest"),
        "itm": None if spot is None else intrinsic(right, strike, spot) > 0,
        "standard": (contract or {}).get("standard", True),
        "tradable": (contract or {}).get("tradable", True),
        "indicative": feed == DEFAULT_FEED,
    })


async def chain(ctx: ChainCtx, underlying: str, expiry: str | date, right: str | None = None,
                strikes_around: int = 10) -> dict:
    """The chain of one expiry: rows {strike, call, put} sorted by strike, the
    `strikes_around` strikes on each side of the at-the-money one."""
    underlying = underlying.strip().upper()
    if right not in (None, "call", "put"):
        raise SMTError(ErrorCode.INVALID_ORDER, "right deve essere call o put", {"field": "right"})
    try:
        day = expiry if isinstance(expiry, date) else date.fromisoformat(str(expiry))
    except ValueError:
        raise SMTError(ErrorCode.INVALID_ORDER, "scadenza non valida (AAAA-MM-GG)",
                       {"field": "expiry"}) from None
    n = max(1, min(int(strikes_around), MAX_STRIKES_AROUND))
    provider, _ = await _provider(ctx)
    now = ctx.at()
    today = _ny_today(now)

    async def contracts() -> dict:
        rows = await _call(lambda: provider.list_contracts(
            underlying, expiry_gte=day, expiry_lte=day, right=right))
        return {r.symbol: {"open_interest": r.open_interest, "standard": r.standard,
                           "tradable": r.tradable, "penny": r.penny} for r in rows}

    async def build() -> dict:
        spot = await _spot(ctx, underlying)
        band = {} if spot is None else {"strike_gte": (spot * (1 - STRIKE_BAND)).quantize(Decimal(1)),
                                        "strike_lte": (spot * (1 + STRIKE_BAND)).quantize(Decimal(1))}
        snaps = await _call(lambda: provider.chain_snapshots(underlying, expiry=day, right=right,
                                                             **band))
        info = await _cached(ctx, f"opt:contracts:{underlying}:{day}:{right or 'all'}",
                             CONTRACTS_TTL_S, contracts)
        from smtrading.options.occ import parse_occ

        by_strike: dict[Decimal, dict] = {}
        years = Decimal(max((day - today).days, 0)) / Decimal(365)
        for s in snaps:
            try:
                o = parse_occ(s.symbol)
            except SMTError:
                continue
            row = by_strike.setdefault(o.strike, {"call": None, "put": None})
            row[o.right] = _side(s, info.get(s.symbol), right=o.right, strike=o.strike,
                                 spot=spot, years=years, feed=provider.feed)
        strikes = sorted(by_strike)
        if spot is not None and strikes:
            atm = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))
            strikes = strikes[max(0, atm - n): atm + n + 1]
        return to_jsonable({
            "underlying": underlying, "expiry": day.isoformat(), "dte": (day - today).days,
            "spot": spot, "feed": provider.feed, "indicative": provider.feed == DEFAULT_FEED,
            "rows": [{"strike": k, **by_strike[k]} for k in strikes],
        })

    return await _cached(ctx, f"opt:chain:{underlying}:{day}:{right or 'all'}:{n}", CHAIN_TTL_S,
                         build)
