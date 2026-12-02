"""The price history's backfill and evening refresh: provider bars fetched while the markets are closed, within the
providers' limits, resumable symbol by symbol.

Backfill (`backfill_pass`): every active instrument gets a `price_backfill` row per kind, 1d back to YEARS_1D years, 1m
back to DAYS_1M days. A step asks the router (`history_bars`: no cache, no «raccolta» copy, the same rate limiter and
quota counting) for one chunk before the row's cursor (1d: the whole span at once; 1m: CHUNK_1M), from the most recent
backwards, writes the bars and the coverage, and moves the cursor. Rows are taken round-robin (fewest calls first,
daily bars before minute bars), at most `calls` per pass. A provider is used only while it has used less than
HOUR_SHARE of its hourly budget and DAY_SHARE of its daily one (`allow`). The row is done when the cursor reaches the
target, or when the provider's history ends: an answer that starts late (coverage from its first bar), or
MAX_EMPTY_1M empty minute chunks in a row; a symbol no provider supports is done with a note. Errors leave the row
pending with the last error as note (retried in a later pass, after the others).

Evening refresh (`refresh_pass`): once per Rome day, the last REFRESH_DAYS daily bars of every active instrument (the
day just closed, late corrections). A stored close that differs by more than ADJUST_SHARE from the new one (a split
or an adjusted history) drops the symbol's daily history and restarts its backfill.

Days whose bars change here are marked `stale` in `storico_sends` (sent again to Neurograph with a higher version).
Nothing here places or changes an order."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.instruments.models import Instrument
from smtrading.marketdata import quota
from smtrading.marketdata.types import Timeframe
from smtrading.storico import store
from smtrading.storico.models import PriceBackfill
from smtrading.storico.writer import count_rows

log = logging.getLogger("smtrading.storico")

YEARS_1D = 10
DAYS_1M = 365
CHUNK_1M = timedelta(days=7)
MAX_EMPTY_1M = 3
REFRESH_DAYS = 7
ADJUST_SHARE = Decimal("0.02")
HOUR_SHARE = 0.5
DAY_SHARE = 0.25
NOTE_MAX = 300
TF = {"1d": Timeframe.d1, "1m": Timeframe.m1}


def target_of(kind: str, now: datetime) -> datetime:
    return _day_start(now) - (timedelta(days=round(365.25 * YEARS_1D)) if kind == "1d" else timedelta(days=DAYS_1M))


def _day_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def make_allow(redis: Any) -> Callable[[str, quota.Budget | None], Awaitable[bool]]:
    """A provider may serve the backfill while it has used less than HOUR_SHARE of its hourly budget and DAY_SHARE
    of its daily one, and is not blocked by a 429."""
    async def allow(name: str, budget: quota.Budget | None) -> bool:
        if redis is None:
            return True
        try:
            used = (await quota.usage(redis, [name])).get(name)
        except Exception:  # noqa: BLE001  unreadable: not tonight
            return False
        if used is None:
            return True
        if used.blocked_until is not None:
            return False
        if budget is not None and budget.per_hour and used.hour >= HOUR_SHARE * budget.per_hour:
            return False
        return not (budget is not None and budget.per_day and used.day >= DAY_SHARE * budget.per_day)
    return allow


async def mark_stale(session: AsyncSession, kind: str, lo: datetime, hi: datetime) -> None:
    """The «storico» days of [lo, hi] already confirmed by Neurograph are sent again (higher version)."""
    await session.execute(text(
        "UPDATE storico_sends SET status = 'stale' WHERE tipo = :k AND giorno >= :a AND giorno <= :b "
        "AND status = 'confirmed'"), {"k": kind, "a": lo.date(), "b": hi.date()})


async def seed(session: AsyncSession, now: datetime) -> int:
    """A backfill row per active instrument and kind (new instruments included). Returns the rows added."""
    syms = (await session.scalars(select(Instrument.symbol).where(Instrument.active.is_(True)))).all()
    if not syms:
        return 0
    rows = [{"symbol": s, "kind": k, "target_ts": target_of(k, now)} for s in syms for k in store.KINDS]
    result = await session.execute(insert(PriceBackfill).values(rows).on_conflict_do_nothing())
    return int(getattr(result, "rowcount", 0) or 0)


@dataclass
class PassResult:
    calls: int = 0
    bars: int = 0
    done: int = 0
    errors: int = 0
    refreshed: int = 0
    reset: int = 0

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


def _note(text_: str) -> str:
    return text_[:NOTE_MAX]


async def _step(session: AsyncSession, router: Any, row: PriceBackfill, now: datetime, allow, out: PassResult,
                redis: Any) -> None:
    kind = row.kind
    hi = row.cursor_ts or _day_start(now)
    lo = row.target_ts if kind == "1d" else max(row.target_ts, hi - CHUNK_1M)
    if hi <= row.target_ts:
        row.status = "done"
        return
    ans = await router.history_bars(row.symbol, TF[kind], lo, hi, allow=allow)
    out.calls += 1
    row.calls += 1
    row.updated_at = now
    if ans.bars is None:
        if ans.unsupported and not ans.errors and not ans.skipped:
            row.status, row.note = "done", "nessun fornitore ha questo simbolo"
            out.done += 1
        elif ans.errors and not ans.rate_limited:
            row.note = _note("; ".join(f"{k}: {v}" for k, v in sorted(ans.errors.items())))
            out.errors += 1
        return
    bars = [b for b in ans.bars if lo <= b.ts < hi]
    row.provider = ans.provider
    if bars:
        n = await store.write_bars(session, kind, store.bar_rows(row.symbol, ans.provider or "", bars))
        row.bars += n
        out.bars += n
        await count_rows(redis, kind, n)
        await mark_stale(session, kind, lo, hi)
    if ans.complete:
        await store.add_coverage(session, row.symbol, kind, lo, hi)
        row.cursor_ts, row.empty_chunks = lo, 0
        if lo <= row.target_ts:
            row.status, row.note = "done", None
            out.done += 1
        return
    if bars:  # the provider's history starts inside the chunk
        first = min(b.ts for b in bars)
        await store.add_coverage(session, row.symbol, kind, first, hi)
        row.cursor_ts, row.status = first, "done"
        row.note = _note(f"storia del fornitore {ans.provider} dal {first:%d/%m/%Y}")
        out.done += 1
        return
    row.empty_chunks += 1  # nothing in the chunk: a holiday, or the end of the provider's history
    row.cursor_ts = lo
    if kind == "1d" or row.empty_chunks >= MAX_EMPTY_1M:
        row.status = "done"
        row.note = _note(f"fine della storia del fornitore ({ans.provider})")
        out.done += 1


async def backfill_pass(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, *,
                        calls: int, redis: Any = None, out: PassResult | None = None) -> PassResult:
    out = out or PassResult()
    allow = make_allow(redis)
    async with sessionmaker() as session:
        await seed(session, now)
        await session.commit()
    while out.calls < calls:
        async with sessionmaker() as session:
            ids = (await session.execute(
                select(PriceBackfill.symbol, PriceBackfill.kind).where(PriceBackfill.status == "pending")
                .order_by(PriceBackfill.kind, PriceBackfill.calls, PriceBackfill.symbol)
                .limit(min(50, calls - out.calls)))).all()
        if not ids:
            break
        before = out.calls
        for sym, kind in ids:
            if out.calls >= calls:
                break
            try:
                async with sessionmaker() as session:
                    row = await session.get(PriceBackfill, (sym, kind), with_for_update=True)
                    if row is None or row.status != "pending":
                        continue
                    await _step(session, router, row, now, allow, out, redis)
                    await session.commit()
            except Exception as e:
                log.warning("storico backfill %s %s failed: %s", sym, kind, type(e).__name__, exc_info=True)
                out.errors += 1
                out.calls += 1
        if out.calls == before:  # every row was skipped: nothing more to do now
            break
    return out


async def _refresh_one(session: AsyncSession, router: Any, row: PriceBackfill, now: datetime, today: date, allow,
                       out: PassResult, redis: Any) -> None:
    lo = _day_start(now) - timedelta(days=REFRESH_DAYS)
    ans = await router.history_bars(row.symbol, Timeframe.d1, lo, now, allow=allow)
    out.calls += 1
    if ans.bars is None:
        if not ans.rate_limited:
            row.refreshed_on = today  # unsupported or failing tonight: tomorrow again
        return
    stored = {r.day: r.close for r in await store.read_bar_rows(session, row.symbol, "1d", lo, now)
              if r.provider != store.TICKS}
    adjusted = any(
        (old := stored.get(store.day_of(b.ts))) is not None and old > 0
        and abs(b.close - old) / old > ADJUST_SHARE for b in ans.bars)
    if adjusted:
        await store.drop_history(session, row.symbol, "1d")
        row.status, row.cursor_ts, row.empty_chunks = "pending", None, 0
        row.target_ts = target_of("1d", now)
        row.note = _note("storico rettificato dal fornitore (frazionamento o aggiustamento): da riprendere")
        out.reset += 1
        await mark_stale(session, "1d", row.target_ts, now)
    if ans.bars:
        n = await store.write_bars(session, "1d", store.bar_rows(row.symbol, ans.provider or "", ans.bars))
        out.bars += n
        await count_rows(redis, "1d", n)
        await mark_stale(session, "1d", lo, now)
    stop = now - timedelta(days=3)
    if ans.complete and lo < stop:
        await store.add_coverage(session, row.symbol, "1d", lo, stop)
    row.refreshed_on = today
    out.refreshed += 1


async def refresh_pass(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, today: date, *,
                       calls: int, redis: Any = None, out: PassResult | None = None) -> PassResult:
    """The evening refresh of the daily bars, at most `calls` provider calls; True in `done` when every row is
    refreshed for `today`."""
    out = out or PassResult()
    allow = make_allow(redis)
    async with sessionmaker() as session:
        await seed(session, now)
        await session.commit()
        syms = (await session.scalars(
            select(PriceBackfill.symbol).where(PriceBackfill.kind == "1d")
            .where((PriceBackfill.refreshed_on.is_(None)) | (PriceBackfill.refreshed_on < today))
            .order_by(PriceBackfill.symbol).limit(max(calls - out.calls, 0)))).all()
    for sym in syms:
        if out.calls >= calls:
            break
        try:
            async with sessionmaker() as session:
                row = await session.get(PriceBackfill, (sym, "1d"), with_for_update=True)
                if row is None:
                    continue
                await _refresh_one(session, router, row, now, today, allow, out, redis)
                await session.commit()
        except Exception as e:
            log.warning("storico refresh %s failed: %s", sym, type(e).__name__, exc_info=True)
            out.errors += 1
            out.calls += 1
    return out


async def refresh_left(session: AsyncSession, today: date) -> int:
    return int(await session.scalar(
        select(func.count()).select_from(PriceBackfill).where(PriceBackfill.kind == "1d")
        .where((PriceBackfill.refreshed_on.is_(None)) | (PriceBackfill.refreshed_on < today))) or 0)


async def reset_symbol(session: AsyncSession, symbol: str, kind: str, now: datetime) -> None:
    """Start the backfill of (symbol, kind) again (CLI, tests)."""
    await session.execute(update(PriceBackfill).where(PriceBackfill.symbol == symbol, PriceBackfill.kind == kind)
                          .values(status="pending", cursor_ts=None, empty_chunks=0, note=None,
                                  target_ts=target_of(kind, now)))
