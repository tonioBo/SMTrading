"""The nightly snapshot for the Laboratorio (worker job «lab istantanea», owner decision of 08/12/2026, spec
2026-12-08-lab-universo-storico-design.md): what SMTrading can read today and nobody can give back later, kept with
the time it was read, so that in a few years the lab has a history «as it was known then».

Every CHECK_S, in the night window [START_AT, END_AT) Europe/Rome (after the US close, before the EU open), for the
trading day just closed (`night_day`: the Rome date of the evening; Saturday and Sunday nights take nothing):

- `fondamentali`: the fundamentals of every active US and European stock (MARKETS; ETFs left out) through the
  market-data router (its quota and rate limits, its providers in their order: Finnhub then Yahoo by default), never
  from its cache (`fresh`: a cached answer could be the previous night's), one symbol at a time, YAHOO_GAP_S between
  the calls that took time, each call leaving the router's BACKGROUND_RESERVE of the bucket to the quotes. One row per
  symbol in `fundamentals_snapshots` with `collected_at` = the time of the answer (the lab's `known_at`) and
  `provider` = who answered (the vendors define P/E and yield differently). Resumable: a symbol already written for the day is not asked again; a night stopped by END_AT is
  resumed the next night only for yesterday's day (older days stay as they are). A symbol the providers refuse is
  counted and skipped (asked again RATE_ATTEMPTS times when only refused by the rate limit).

- `sestante`, only when the portal's switch is on (`app_settings` SETTINGS_KEY `{"sestante_on": true}`, off by
  default: switched on by a person after Sestante's answer and Matteo's yes): for the 300 US stocks of the month
  (`month_set`: highest mean close × volume over the 60 trading days before the month's first day, fixed once per
  month in `lab_snapshot_sets`), `get_forecast` (h 5), `get_regime` (h 5) and `get_trend_status` on our own daily
  bars (600; 500 for the trend; no provider call), one call at a time, at least SESTANTE_GAP_S from the end of a
  call to the start of the next (Sestante's ask, posta 22 of 08/12: 900 calls a night, one at a time, 1 s apart,
  about 30–40 minutes; our bars are sent, so the whole window 23:45–05:00 is fine), with SMTrading's key and the
  caller CALLER. One row per symbol and tool in `sestante_snapshots` (`answered_at` = the lab's `known_at`) with, so
  that an answer can be recomputed and checked (migration 0069): `versione` (Sestante's own {strumento, codice,
  allenato_fino} of the answer), `bars_sha256` and `bars_n` (bars_fingerprint of the bars sent) and `storico_1d`
  ({version, status} of the day's «storico 1d» file sent to Sestante, null when not sent yet). An error is a row too
  (`status = "errore"`, the message, `http_status` when Sestante refused), never retried the same night; after
  MAX_ERRORS_IN_ROW errors in a row the night stops («fermato»: Sestante is down). A symbol whose history is too
  short gets a row without a call (message BARS_SHORT…, counted as «senza_barre», not as Sestante's error). Today's
  night only (an answer is of the time it is given).

The two steps run side by side: one failing or slow never holds the other. Each day's step is marked done in
`job_runs` (JOB, f"{day}:fondamentali" / f"{day}:sestante") once every symbol was asked (or the Sestante night was
stopped). Fundamentals: about 3.400 stocks (2.350 US, 1.050 EU on 08/12), about 3 hours a night at 24 symbols a
minute at most (48 Finnhub requests of its 60, or 24 Yahoo requests: under its 2.000 an hour); Sestante: 900 calls, about 30–40 minutes."""

import asyncio
import hashlib
import json
import logging
import time as _time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.jobs.runs import job_done, run_job_once
from smtrading.lab.snapshot_models import FundamentalsSnapshot, SestanteSnapshot, SnapshotSet
from smtrading.marketdata.types import Bar
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
JOB = "lab.snapshot"
CHECK_S = 60
START_AT, END_AT = time(23, 45), time(5, 0)
YAHOO_GAP_S = 2.5  # Finnhub (first for fundamentals) spends 2 requests per symbol: 48/min of its 60
CACHE_HIT_S = 0.05  # a router answer faster than this came from its cache: no pause after it
RATE_WAIT_S = 20.0
RATE_ATTEMPTS = 3
RATE_LIMITED = "rate_limited"
# market -> asset class of its stocks: Europe too (owner, 08/12: «anche Europa», history that cannot be recovered)
MARKETS = ("US", "EU")
ASSET_CLASSES = {"US": AssetClass.us_equity, "EU": AssetClass.eu_equity}
NOT_STOCKS = ("ETF",)  # instruments.sector of funds: no fundamentals worth a request
SETTINGS_KEY = "lab_snapshot"  # app_settings: {"sestante_on": bool}, the portal's «Sestante» page
SESTANTE_N = 300
SESTANTE_MARKET = "US"
SET_WINDOW = 60  # trading days of close × volume before the month
SET_MIN_BARS = 40  # fewer bars in the window: not ranked (a new listing, a gap in the history)
TOOLS = ("forecast", "regime", "trend")
HORIZON = 5
N_BARS = {"forecast": 600, "regime": 600, "trend": 500}
MIN_BARS = {"forecast": 101, "regime": 101, "trend": 220}  # as the tools (tools_forecast / tools_trend)
SESTANTE_GAP_S = 1.0  # Sestante: one call at a time, at least 1 s apart (posta 22, 08/12)
PACE_MARGIN_S = 0.01  # added to each pause: a timer that wakes a hair early never makes it shorter
MAX_ERRORS_IN_ROW = 20
# who calls, for Sestante's call log (the tools send the agent's name or the portal's page); Sestante's ask (08/12)
CALLER = {"tipo": "laboratorio", "nome": "istantanea"}
BARS_SHORT = "barre insufficienti"  # the message of a row written without a call (our history too short)


def bars_fingerprint(bars: list[Bar]) -> str:
    """sha256 (hex) of the bars sent to Sestante, canonical: the request's «barre» list ({t, o, h, l, c}: ISO time,
    floats) as JSON with sorted keys and no spaces (`separators=(",", ":")`), UTF-8."""
    from smtrading.mcp.neurograph_http import bars_payload

    canon = json.dumps(bars_payload(bars), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def in_window(now: datetime) -> bool:
    t = now.astimezone(ROME).time()
    return t >= START_AT or t < END_AT


def night_day(now: datetime) -> date:
    """The trading day a night belongs to: the Rome date of its evening (02:00 on the 9th → the 8th)."""
    local = now.astimezone(ROME)
    return local.date() - timedelta(days=1) if local.time() < END_AT else local.date()


def _key(day: date, step: str) -> str:
    return f"{day.isoformat()}:{step}"


class Store(Protocol):
    async def stocks(self, asset_classes: list[str]) -> list[str]: ...
    async def fundamentals_done(self, day: date) -> set[str]: ...
    async def write_fundamentals(self, row: dict[str, Any]) -> None: ...
    async def is_done(self, key: str) -> bool: ...
    async def mark_done(self, key: str) -> None: ...
    async def sestante_on(self) -> bool: ...
    async def month_set(self, month: str) -> list[str]: ...
    async def daily_bars(self, symbol: str, day: date, n: int) -> list[Bar]: ...
    async def sestante_done(self, day: date) -> set[tuple[str, str]]: ...
    async def write_sestante(self, row: dict[str, Any]) -> None: ...
    async def storico_1d(self, day: date) -> dict[str, Any] | None: ...


async def load_sestante_on(session: AsyncSession) -> bool:
    from smtrading.risk.models import AppSetting

    value = await session.scalar(select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY))
    return bool(isinstance(value, dict) and value.get("sestante_on") is True)


def _first_of(month: str) -> date:
    y, m = month.split("-")
    return date(int(y), int(m), 1)


async def month_set(session: AsyncSession, month: str) -> list[str]:
    """The SESTANTE_N US stocks (active, ETFs left out) with the highest mean close × volume over their last
    SET_WINDOW daily bars before the month's first day (at least SET_MIN_BARS of them); ties by symbol. Computed
    once and stored in `lab_snapshot_sets`: a month already stored is read, never recomputed."""
    stored = (await session.execute(
        select(SnapshotSet.symbol).where(SnapshotSet.month == month).order_by(SnapshotSet.rank))).scalars().all()
    if stored:
        return list(stored)
    first = _first_of(month)
    rows = (await session.execute(text("""
        WITH c AS (
            SELECT b.symbol, b.close * b.volume AS dv,
                   row_number() OVER (PARTITION BY b.symbol ORDER BY b.day DESC) AS rn
            FROM bars_1d b JOIN instruments i ON i.symbol = b.symbol
            WHERE i.asset_class = :cls AND i.active AND coalesce(i.sector, '') NOT IN :not_stocks
              AND b.day < :first AND b.day >= :since AND b.volume IS NOT NULL)
        SELECT symbol, avg(dv) AS dv FROM c WHERE rn <= :w GROUP BY symbol HAVING count(*) >= :min_bars
        ORDER BY dv DESC, symbol LIMIT :n
    """).bindparams(bindparam("not_stocks", expanding=True)), {
        "cls": ASSET_CLASSES[SESTANTE_MARKET].value, "not_stocks": list(NOT_STOCKS), "first": first,
        "since": first - timedelta(days=SET_WINDOW * 2 + 14), "w": SET_WINDOW, "min_bars": SET_MIN_BARS,
        "n": SESTANTE_N})).all()
    if not rows:
        return []
    values = [{"month": month, "symbol": r.symbol, "rank": i + 1, "dollar_volume": r.dv} for i, r in enumerate(rows)]
    await session.execute(insert(SnapshotSet).values(values).on_conflict_do_nothing())
    await session.commit()
    return [r.symbol for r in rows]


class DbStore:
    """The snapshot's reads and writes on the database (one short session each)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def stocks(self, asset_classes: list[str]) -> list[str]:
        async with self._sm() as session:
            rows = await session.scalars(
                select(Instrument.symbol).where(
                    Instrument.active.is_(True), Instrument.asset_class.in_(asset_classes),
                    or_(Instrument.sector.is_(None), Instrument.sector.not_in(NOT_STOCKS)))
                .order_by(Instrument.symbol))
            return list(rows)

    async def fundamentals_done(self, day: date) -> set[str]:
        async with self._sm() as session:
            return set(await session.scalars(
                select(FundamentalsSnapshot.symbol).where(FundamentalsSnapshot.day == day)))

    async def write_fundamentals(self, row: dict[str, Any]) -> None:
        stmt = insert(FundamentalsSnapshot).values(**row)
        stmt = stmt.on_conflict_do_update(index_elements=["day", "symbol"],
                                          set_={k: stmt.excluded[k] for k in row if k not in ("day", "symbol")})
        async with self._sm() as session, session.begin():
            await session.execute(stmt)

    async def is_done(self, key: str) -> bool:
        async with self._sm() as session:
            return await job_done(session, JOB, key)

    async def mark_done(self, key: str) -> None:
        async with self._sm() as session, session.begin():
            await run_job_once(session, JOB, key)

    async def sestante_on(self) -> bool:
        async with self._sm() as session:
            return await load_sestante_on(session)

    async def month_set(self, month: str) -> list[str]:
        async with self._sm() as session:
            return await month_set(session, month)

    async def daily_bars(self, symbol: str, day: date, n: int) -> list[Bar]:
        """Our own last `n` daily bars up to `day` (a daily bar of day D is stamped within 12 hours of D 00:00 UTC)."""
        from smtrading.storico.store import read_bars

        end = datetime.combine(day, time(12), UTC)
        start = end - timedelta(days=n * 2 + 30)
        async with self._sm() as session:
            bars = await read_bars(session, symbol, "1d", start, end)
        return bars[-n:]

    async def sestante_done(self, day: date) -> set[tuple[str, str]]:
        async with self._sm() as session:
            rows = await session.execute(
                select(SestanteSnapshot.symbol, SestanteSnapshot.tool).where(SestanteSnapshot.day == day))
            return {(r.symbol, r.tool) for r in rows}

    async def storico_1d(self, day: date) -> dict[str, Any] | None:
        """{version, status} of the day's «storico 1d» file sent to Sestante (`storico_sends`), None if never sent."""
        from smtrading.storico.models import StoricoSend

        async with self._sm() as session:
            row = (await session.execute(select(StoricoSend.version, StoricoSend.status).where(
                StoricoSend.tipo == "1d", StoricoSend.giorno == day))).first()
        return {"version": row.version, "status": row.status} if row else None

    async def write_sestante(self, row: dict[str, Any]) -> None:
        stmt = insert(SestanteSnapshot).values(**row)
        stmt = stmt.on_conflict_do_update(index_elements=["day", "symbol", "tool"],
                                          set_={k: stmt.excluded[k] for k in row if k not in ("day", "symbol", "tool")})
        async with self._sm() as session, session.begin():
            await session.execute(stmt)


class SestanteTools:
    """The real calls: the tools' own functions on bars already read (`forecast_from_bars`, `regime_from_bars`,
    `trend_from_bars`), with SMTrading's key and CALLER; any failure is an SMTError PROVIDER_UNAVAILABLE (details
    {"http_status"} when Sestante refused). `meta` gets Sestante's «versione» of the answer."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def __call__(self, tool: str, symbol: str, bars: list[Bar], meta: dict[str, Any]) -> dict:
        from smtrading.marketdata.types import Timeframe
        from smtrading.mcp.tools_forecast import forecast_from_bars
        from smtrading.mcp.tools_regime import regime_from_bars
        from smtrading.mcp.tools_trend import trend_from_bars

        async with self._sm() as session:
            if tool == "forecast":
                return await forecast_from_bars(session, symbol, Timeframe.d1, HORIZON, bars, caller=CALLER,
                                                meta=meta)
            if tool == "regime":
                return await regime_from_bars(session, symbol, Timeframe.d1, HORIZON, bars, caller=CALLER, meta=meta)
            return await trend_from_bars(session, symbol, bars, caller=CALLER, meta=meta)


def _rate_limited(e: SMTError) -> bool:
    errors = (e.details or {}).get("errors") or {}
    return bool(errors) and all(v == RATE_LIMITED for v in errors.values())


def fundamentals_row(day: date, f: Any, collected_at: datetime, provider: str | None = None) -> dict[str, Any]:
    """`provider`: who answered (the router's `served`), else "router"."""
    extra = dict(f.extra or {})
    return {"day": day, "symbol": f.symbol, "provider": str(provider or extra.get("provider") or "router")[:16],
            "collected_at": collected_at, "market_cap": f.market_cap, "pe": f.pe, "eps": f.eps,
            "dividend_yield": f.dividend_yield, "high_52w": f.high_52w, "low_52w": f.low_52w,
            "currency": f.currency, "extra": _jsonable(extra) or None}


def _jsonable(v: Any) -> Any:
    from smtrading.mcp.dto import to_jsonable

    return to_jsonable(v)


async def snapshot_fundamentals(
    store: Store, router: Any, day: date, now: Callable[[], datetime], *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, timer: Callable[[], float] = _time.monotonic,
) -> dict[str, Any]:
    """The fundamentals of the day's stocks not written yet: {"ok", "errore", "finito"} (finito False: stopped by
    the end of the window, the rest is for the next tick or night)."""
    symbols = await store.stocks([ASSET_CLASSES[m].value for m in MARKETS])
    done = await store.fundamentals_done(day)
    out: dict[str, Any] = {"ok": 0, "errore": 0, "finito": True}
    for sym in symbols:
        if sym in done:
            continue
        if not in_window(now()):
            out["finito"] = False
            break
        for attempt in range(RATE_ATTEMPTS):
            started = timer()
            try:
                served: dict[str, str] = {}
                f = await router.get_fundamentals(sym, background=True, fresh=True, served=served)
            except SMTError as e:
                elapsed = timer() - started
                if _rate_limited(e) and attempt + 1 < RATE_ATTEMPTS:
                    await sleep(RATE_WAIT_S)
                    continue
                out["errore"] += 1
                log.debug("lab snapshot: fundamentals of %s not read (%s)", sym, e.message)
            except Exception as e:  # noqa: BLE001  one symbol never stops the night
                elapsed = timer() - started
                out["errore"] += 1
                log.debug("lab snapshot: fundamentals of %s failed (%s)", sym, type(e).__name__)
            else:
                elapsed = timer() - started
                await store.write_fundamentals(fundamentals_row(day, f, now(), served.get("provider")))
                out["ok"] += 1
            if elapsed > CACHE_HIT_S:
                await sleep(YAHOO_GAP_S)
            break
        await job_tick()
    return out


ToolCaller = Callable[[str, str, list[Bar], dict[str, Any]], Awaitable[dict]]


async def snapshot_sestante(
    store: Store, day: date, now: Callable[[], datetime], *, call_tool: ToolCaller,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, timer: Callable[[], float] = _time.monotonic,
) -> dict[str, Any]:
    """Sestante's answers for the month's stocks not written yet for `day`: {"ok", "errore", "senza_barre", "finito",
    "fermato"}, or {"esito": "spenta"} with the switch off (no call at all). One call at a time, never two within
    SESTANTE_GAP_S (measured on `timer` from the end of the previous call: a sleep that wakes early waits again)."""
    if not await store.sestante_on():
        return {"esito": "spenta"}
    symbols = await store.month_set(day.strftime("%Y-%m"))
    done = await store.sestante_done(day)
    out: dict[str, Any] = {"ok": 0, "errore": 0, "senza_barre": 0, "finito": True, "fermato": False}
    in_row = 0
    last_end: float | None = None

    async def pace() -> None:
        if last_end is None:
            return
        while (wait := SESTANTE_GAP_S - (timer() - last_end)) > 0:
            await sleep(wait + PACE_MARGIN_S)

    for sym in symbols:
        todo = [t for t in TOOLS if (sym, t) not in done]
        if not todo:
            continue
        bars = await store.daily_bars(sym, day, max(N_BARS.values()))
        storico = await store.storico_1d(day)
        for tool in todo:
            if not in_window(now()):
                out["finito"] = False
                return out
            tool_bars = bars[-N_BARS[tool]:]
            row: dict[str, Any] = {"day": day, "symbol": sym, "tool": tool, "asked_at": now(),
                                   "answered_at": None, "status": "errore", "message": None, "answer": None,
                                   "versione": None, "http_status": None, "bars_n": len(tool_bars),
                                   "bars_sha256": bars_fingerprint(tool_bars) if tool_bars else None,
                                   "storico_1d": storico}
            if len(tool_bars) < MIN_BARS[tool]:  # no call: our history is too short, not Sestante's fault
                row["message"] = f"{BARS_SHORT} ({len(tool_bars)} < {MIN_BARS[tool]})"
                row["bars_sha256"] = None  # nothing was sent
                await store.write_sestante(row)
                out["senza_barre"] += 1
                continue
            await pace()
            row["asked_at"] = now()
            meta: dict[str, Any] = {}
            try:
                answer = await call_tool(tool, sym, tool_bars, meta)
            except Exception as e:  # noqa: BLE001  stored, the night goes on
                row["message"] = (e.message if isinstance(e, SMTError) else f"{type(e).__name__}: {e}")[:500]
                if isinstance(e, SMTError) and isinstance((e.details or {}).get("http_status"), int):
                    row["http_status"] = e.details["http_status"]  # type: ignore[index]
                out["errore"] += 1
                in_row += 1
            else:
                row.update(answered_at=now(), status="ok", answer=_jsonable(answer),
                           versione=_jsonable(meta.get("versione")))
                out["ok"] += 1
                in_row = 0
            last_end = timer()
            await store.write_sestante(row)
            await job_tick()
            if in_row >= MAX_ERRORS_IN_ROW:
                log.warning("lab snapshot: Sestante failed %d times in a row, stopped for tonight", in_row)
                out["fermato"] = True
                return out
    return out


class LabSnapshotJob:
    """The worker job «lab istantanea»: `tick()` runs the night's steps that are due."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession] | None, router: Any, redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), settings: Any = None,
                 store: Store | None = None, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 call_tool: ToolCaller | None = None,
                 check_s: float = CHECK_S) -> None:
        self._sm = sessionmaker
        self._router = router
        self._redis = redis
        self._clock = clock
        self._settings = settings
        self._store: Store = store if store is not None else DbStore(sessionmaker)  # type: ignore[arg-type]
        self._sleep = sleep
        self._call_tool = call_tool if call_tool is not None else SestanteTools(sessionmaker)  # type: ignore[arg-type]
        self._check_s = check_s

    async def _fundamentals_days(self, day: date) -> list[date]:
        """Yesterday's day first when its night was stopped half-way, then today's."""
        days: list[date] = []
        yesterday = day - timedelta(days=1)
        if (yesterday.weekday() < 5 and not await self._store.is_done(_key(yesterday, "fondamentali"))
                and await self._store.fundamentals_done(yesterday)):
            days.append(yesterday)
        if not await self._store.is_done(_key(day, "fondamentali")):
            days.append(day)
        return days

    async def fundamentals_step(self, day: date) -> dict[str, Any] | None:
        result: dict[str, Any] | None = None
        for d in await self._fundamentals_days(day):
            result = await snapshot_fundamentals(self._store, self._router, d, self._clock, sleep=self._sleep)
            log.info("lab snapshot: fundamentals of %s: %s", d, result)
            if not result["finito"]:
                break
            await self._store.mark_done(_key(d, "fondamentali"))
        return result

    async def sestante_step(self, day: date) -> dict[str, Any] | None:
        key = _key(day, "sestante")
        if await self._store.is_done(key):
            return None
        result = await snapshot_sestante(self._store, day, self._clock, call_tool=self._call_tool, sleep=self._sleep)
        if "esito" not in result:
            log.info("lab snapshot: Sestante of %s: %s", day, result)
            if result["finito"]:
                await self._store.mark_done(key)
        return result

    async def _step(self, name: str, fn: Callable[[date], Awaitable[dict[str, Any] | None]],
                    day: date) -> dict[str, Any] | None:
        try:
            return await fn(day)
        except Exception as e:  # one step never stops the other
            log.warning("lab snapshot: %s step failed", name, exc_info=True)
            return {"esito": type(e).__name__}

    async def tick(self) -> dict[str, Any] | None:
        now = self._clock()
        if not in_window(now):
            return None
        day = night_day(now)
        if day.weekday() >= 5:
            return None
        steps = (("fondamentali", self.fundamentals_step), ("sestante", self.sestante_step))
        results = await asyncio.gather(*(self._step(name, fn, day) for name, fn in steps))
        out = {name: got for (name, _), got in zip(steps, results, strict=True) if got is not None}
        return out or None

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("lab snapshot failed")
            else:
                await job_tick()
            await self._sleep(self._check_s)
