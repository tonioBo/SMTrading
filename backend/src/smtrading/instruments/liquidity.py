"""«Filtro di liquidità» of the catalog (owner decision of 02/12/2026, «Catalogo più grande»).

The catalog CSVs keep only liquid instruments when they are built (see their comment lines: US 5 USD and 10 million
USD a day, Europe 1 million EUR a day, crypto 1 million USD a day). Once a month this check measures the active
catalog rows again and deactivates the ones that fell below HALF those floors (the gap avoids switching a symbol on
and off at the edge):

- US stocks and ETFs: last close and median daily traded value (close x volume) of the last SESSIONS daily bars,
  Alpaca's consolidated (SIP) feed, BATCH symbols per request;
- European shares and ETFs: Yahoo's 3-month average daily volume x price (v7 quote, 50 per request, through the
  portal's Yahoo gate: the `yahoo` bucket and quota), converted to EUR at Yahoo's rates;
- crypto: the 24-hour volume on Binance (USDT pair) and Kraken (USD pair), one request each.

Never touched: forex; rows the admin or an agent added (`source` manual / auto); a symbol without an answer (no
measure, no decision); a symbol in use - any order or fill ever, an open position, a watchlist item, a price alert,
an automatic rule, an approved strategy, a risk profile's list, or followed by the price stream (`md:tracked`).
Nothing is ever deleted and nothing is reactivated here (a symbol back to liquidity comes back with the next catalog
build, scripts/catalog_build/, or by the admin).

`LiquidityJob` (worker): on the first Saturday of the month from RUN_AT (Rome), once (`job_runs`). By hand:
`python -m smtrading.instruments.liquidity [--apply]` (without --apply it only prints what it would deactivate).
Nothing here places or changes an order."""

import argparse
import asyncio
import json
import logging
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource

log = logging.getLogger("smtrading.instruments.liquidity")

US_MIN_PRICE = 2.5  # USD (half the 5 USD of the catalog build)
US_MIN_VALUE = 5_000_000  # USD a day (half the 10 million)
EU_MIN_VALUE_EUR = 500_000  # EUR a day (half the 1 million)
CRYPTO_MIN_USD = 500_000  # USD in 24 hours (half the 1 million)
SESSIONS = 20
BATCH = 200
JOB = "catalog liquidity"
RUN_AT = time(10, 0)
ROME = ZoneInfo("Europe/Rome")
STATE_KEY = "catalog:liquidity:last"
CHECK_S = 3600
YAHOO_FX = {"USD": "EURUSD=X", "CHF": "EURCHF=X", "SEK": "EURSEK=X", "DKK": "EURDKK=X", "NOK": "EURNOK=X",
            "GBP": "EURGBP=X"}


@dataclass(frozen=True)
class Measure:
    """What a provider says of a symbol: `value` is a day's traded value (USD for us_equity and crypto, EUR for
    eu_equity), `price` the last price (US only)."""
    value: float
    price: float | None = None


class Measures(Protocol):
    async def us(self, symbols: list[str]) -> dict[str, Measure]: ...
    async def eu(self, instruments: list[Instrument]) -> dict[str, Measure]: ...
    async def crypto(self, instruments: list[Instrument]) -> dict[str, Measure]: ...


def too_thin(instrument: Instrument, m: Measure) -> bool:
    if instrument.asset_class is AssetClass.us_equity:
        return (m.price is not None and m.price < US_MIN_PRICE) or m.value < US_MIN_VALUE
    if instrument.asset_class is AssetClass.eu_equity:
        return m.value < EU_MIN_VALUE_EUR
    if instrument.asset_class is AssetClass.crypto:
        return m.value < CRYPTO_MIN_USD
    return False


async def protected_symbols(session: AsyncSession, redis: Any) -> set[str]:
    """The symbols in use (module docstring): never deactivated here."""
    from smtrading.autorules.tables import AutoRule
    from smtrading.engine.models import Fill, Order
    from smtrading.positions.models import Position
    from smtrading.risk.models import RiskProfile
    from smtrading.signals.service import approved_strategies
    from smtrading.watch.models import Alert, WatchlistItem

    out: set[str] = set()
    for col in (Order.symbol, Fill.symbol, WatchlistItem.symbol, Alert.symbol, AutoRule.symbol):
        out |= set(await session.scalars(select(col).distinct()))
    out |= set(await session.scalars(select(Position.symbol).where(Position.qty != 0).distinct()))
    for allowed in await session.scalars(select(RiskProfile.allowed_symbols)):
        out |= set(allowed or [])
    for a in await approved_strategies(session):
        out |= set(a.symbols)
    if redis is not None:
        from smtrading.marketdata.streaming import tracked_symbols
        out |= await tracked_symbols(redis)  # unreadable: raises, nothing is decided
    return {s.strip().upper() for s in out if s}


@dataclass
class Report:
    measured: int = 0
    unmeasured: int = 0
    protected: list[str] = field(default_factory=list)
    deactivated: list[str] = field(default_factory=list)
    by_class: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"measured": self.measured, "unmeasured": self.unmeasured, "protected": self.protected,
                "deactivated": self.deactivated, "by_class": self.by_class}


async def liquidity_check(sessionmaker: async_sessionmaker[AsyncSession], redis: Any, measures: Measures, *,
                          apply: bool) -> Report:
    """Measure the active catalog rows and (with `apply`) deactivate the thin ones not in use."""
    async with sessionmaker() as session:
        rows = list(await session.scalars(
            select(Instrument).where(Instrument.active.is_(True), Instrument.source == InstrumentSource.catalog,
                                     Instrument.asset_class != AssetClass.forex)
            .order_by(Instrument.symbol)))
        keep = await protected_symbols(session, redis)
    by_class: dict[AssetClass, list[Instrument]] = {}
    for i in rows:
        by_class.setdefault(i.asset_class, []).append(i)
    got: dict[str, Measure] = {}
    for cls, measure, arg in (
        (AssetClass.us_equity, measures.us, lambda xs: [i.symbol for i in xs]),
        (AssetClass.eu_equity, measures.eu, lambda xs: xs),
        (AssetClass.crypto, measures.crypto, lambda xs: xs),
    ):
        if not by_class.get(cls):
            continue
        try:
            got.update(await measure(arg(by_class[cls])))
        except Exception:  # noqa: BLE001 - 05/12: one source down (Yahoo's hourly limit) must
            # not fail the monthly check: that class stays unmeasured, so nothing is decided on it
            log.warning("catalog liquidity: %s not measured", cls, exc_info=True)
    report = Report()
    thin: list[str] = []
    for i in rows:
        m = got.get(i.symbol)
        if m is None:
            report.unmeasured += 1
            continue
        report.measured += 1
        if not too_thin(i, m):
            continue
        if i.symbol in keep:
            report.protected.append(i.symbol)
            continue
        thin.append(i.symbol)
        report.by_class[str(i.asset_class)] = report.by_class.get(str(i.asset_class), 0) + 1
    report.deactivated = thin
    if apply and thin:
        async with sessionmaker() as session:
            for k in range(0, len(thin), 500):
                await session.execute(
                    update(Instrument).where(Instrument.symbol.in_(thin[k:k + 500]), Instrument.active.is_(True))
                    .values(active=False).execution_options(synchronize_session=False))
            await session.commit()
        log.info("catalog liquidity: %d instruments deactivated: %s", len(thin), ", ".join(thin[:50]))
    return report


# ------------------------------------------------------------------------------------------------ the providers


class ProviderMeasures:
    """The real measures (module docstring), read-only calls within the shared rate limits and quotas."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, http: Any) -> None:
        self._sm, self._redis, self._http = sessionmaker, redis, http

    async def _token(self, provider: str, per_minute: int) -> None:
        from smtrading.marketdata import quota
        from smtrading.marketdata.ratelimit import acquire
        if self._redis is None:
            return
        for _ in range(120):
            if await acquire(self._redis, provider, per_minute):
                await quota.count(self._redis, provider, 1)
                return
            await asyncio.sleep(1)
        raise RuntimeError(f"{provider}: rate limited")

    async def us(self, symbols: list[str]) -> dict[str, Measure]:
        from smtrading.connectors.service import get_connector_config
        from smtrading.marketdata.providers.alpaca import AlpacaProvider
        async with self._sm() as session:
            config = await get_connector_config(session, "alpaca")
        provider = AlpacaProvider(config, self._http)
        end = datetime.now(UTC) - timedelta(hours=1)
        start = end - timedelta(days=SESSIONS * 2)
        out: dict[str, Measure] = {}
        for i in range(0, len(symbols), BATCH):
            chunk = symbols[i:i + BATCH]
            await self._token("alpaca", AlpacaProvider.default_rate_limit_per_min)
            items = {provider.map_symbol(s, AssetClass.us_equity, None): s for s in chunk}
            bars = await provider.daily_bars_sip(items, start, end)
            for sym, rows in bars.items():
                rows = rows[-SESSIONS:]
                if len(rows) >= SESSIONS // 2:
                    out[sym] = Measure(float(statistics.median(float(b.close * b.volume) for b in rows)),
                                       float(rows[-1].close))
        return out

    async def eu(self, instruments: list[Instrument]) -> dict[str, Measure]:
        from smtrading.marketsportal.fundamentals import yahoo_symbol
        from smtrading.marketsportal.yahoo import PortalYahoo
        yahoo = PortalYahoo(self._redis, self._sm)
        fields = ["symbol", "regularMarketPrice", "averageDailyVolume3Month", "currency"]
        fx_rows, _ = await yahoo.quotes_detailed(list(YAHOO_FX.values()), ["symbol", "regularMarketPrice"])
        per_eur = {"EUR": 1.0} | {c: float(fx_rows[y]["regularMarketPrice"]) for c, y in YAHOO_FX.items()
                                  if (fx_rows.get(y) or {}).get("regularMarketPrice")}
        ys = {yahoo_symbol(i): i for i in instruments}
        rows, _failed = await yahoo.quotes_detailed(list(ys), fields)
        out: dict[str, Measure] = {}
        for ysym, q in rows.items():
            inst = ys.get(ysym)
            price, volume = q.get("regularMarketPrice"), q.get("averageDailyVolume3Month")
            if inst is None or not price or volume is None or q.get("currency") != inst.currency:
                continue  # GBp, a changed listing...: no measure, no decision
            rate = per_eur.get(inst.currency)
            if rate:
                out[inst.symbol] = Measure(float(price) * float(volume) / rate)
        return out

    async def crypto(self, instruments: list[Instrument]) -> dict[str, Measure]:
        await self._token("binance", 600)
        r = await self._http.get("https://api.binance.com/api/v3/ticker/24hr")
        r.raise_for_status()
        binance = {t["symbol"]: float(t["quoteVolume"]) for t in r.json() if t["symbol"].endswith("USDT")}
        await self._token("kraken", 60)
        r = await self._http.get("https://api.kraken.com/0/public/Ticker")
        r.raise_for_status()
        kraken: dict[str, float] = {}
        for key, v in (r.json().get("result") or {}).items():
            kraken[key] = float(v["v"][1]) * float(v["p"][1])
        r = await self._http.get("https://api.kraken.com/0/public/AssetPairs")
        r.raise_for_status()
        alt = {}
        for key, p in (r.json().get("result") or {}).items():
            ws = p.get("wsname") or ""
            if ws.endswith("/USD"):
                base = ws.split("/")[0]
                alt[{"XBT": "BTC", "XDG": "DOGE"}.get(base, base)] = key
        out: dict[str, Measure] = {}
        for i in instruments:
            base = i.symbol.removesuffix("-USD")
            b = binance.get(f"{base}USDT")
            k = kraken.get(alt.get(base, ""))
            if b is None and k is None:
                continue  # on neither exchange: no measure
            out[i.symbol] = Measure((b or 0.0) + (k or 0.0))
        return out


# ------------------------------------------------------------------------------------------------ worker and CLI


def due_key(now: datetime) -> str | None:
    """The month key when the check is due: the first Saturday of the month, from RUN_AT (Rome)."""
    local = now.astimezone(ROME)
    if local.weekday() != 5 or local.day > 7 or local.time() < RUN_AT:
        return None
    return local.strftime("%Y-%m")


class LiquidityJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, http: Any, *,
                 measures: Measures | None = None, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 check_s: float = CHECK_S) -> None:
        self._sm, self._redis, self._clock, self._check_s = sessionmaker, redis, clock, check_s
        self._measures = measures or ProviderMeasures(sessionmaker, redis, http)

    async def tick(self) -> Report | None:
        from smtrading.jobs.runs import job_done, run_job_once
        key = due_key(self._clock())
        if key is None:
            return None
        async with self._sm() as session:
            if await job_done(session, JOB, key):
                return None
        report = await liquidity_check(self._sm, self._redis, self._measures, apply=True)
        from smtrading.flow import pulses
        await pulses.add(self._redis, pulses.LIQUIDITY, n=max(report.measured, 1))  # Prezzi → Database
        async with self._sm() as session, session.begin():
            await run_job_once(session, JOB, key)
        try:
            await self._redis.set(STATE_KEY, json.dumps({"at": self._clock().isoformat(), **report.as_dict()}))
        except Exception:  # noqa: BLE001
            log.debug("catalog liquidity: state not stored")
        return report

    async def run(self) -> None:
        from smtrading.worker.jobstate import job_tick
        while True:
            try:
                await self.tick()
            except Exception:
                log.warning("catalog liquidity check failed; retrying in %ss", self._check_s, exc_info=True)
            await job_tick()
            await asyncio.sleep(self._check_s)


async def _main(apply: bool) -> None:
    import httpx
    from redis.asyncio import Redis

    from smtrading.common.config import get_settings
    from smtrading.common.db import get_sessionmaker

    sm = get_sessionmaker()
    redis = Redis.from_url(get_settings().redis_url)
    async with httpx.AsyncClient(timeout=60) as http:
        report = await liquidity_check(sm, redis, ProviderMeasures(sm, redis, http), apply=apply)
    await redis.aclose()
    print(json.dumps({"apply": apply, **report.as_dict()}, ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="the catalog's liquidity check")
    ap.add_argument("--apply", action="store_true", help="deactivate (without it: only print)")
    asyncio.run(_main(ap.parse_args().apply))
