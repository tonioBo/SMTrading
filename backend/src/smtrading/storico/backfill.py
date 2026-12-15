"""The price history's backfill and evening refresh: provider bars fetched while the markets are closed, within the
providers' limits, resumable symbol by symbol.

Backfill (`backfill_pass`): every active instrument gets a `price_backfill` row for 1d, back to YEARS_1D years (in
practice to the first bar a provider has: the row ends at the first empty or late-starting answer), and one for 1m,
back to DAYS_1M_TRACKED days for the symbols followed by the price stream (`md:tracked`: positions, orders,
watchlists, rules...) and DAYS_1M for the others. A target made deeper (these constants raised, a symbol followed
later) reopens the rows that had reached the old one (`_deepen`); a row ended by the provider's history waits for
its probe (below).
A step asks the router (`history_bars`: no cache, no «raccolta» copy, the same rate limiter and quota counting) for
one chunk before the row's cursor (1d: the whole span at once; 1m: CHUNK_1M), from the most recent backwards, writes
the bars and the coverage, and moves the cursor. Order of a pass:
1. the daily rows never started, BATCH_1D symbols of one class per request (`history_bars_many`: one request for
   many symbols where the first provider takes them, e.g. Alpaca), for the last BATCH_YEARS_1D years (Alpaca's
   consolidated history starts in 2016): the older part and the symbols not answered completely go on one by one;
2. the minute rows whose history is lost while they wait (a provider that keeps only the recent minutes: Yahoo,
   Europe), one by one, with at most SHALLOW_SHARE of the pass's requests;
3. the minute rows, BATCH_1M symbols per request where their chunks line up (same class, same cursor and target);
4. one by one (`due_rows`): daily rows first, then minute rows; within a kind the followed symbols first, then the
   rows without an error, then by liquidity (average daily traded value of the stored daily bars of the last
   LIQ_DAYS days), then the fewest calls. A row whose providers are all skipped for their quota share waits for a
   later pass and the pass goes on with the others.
A pass makes at most `calls` HTTP requests (every page of a paged answer counts, `storico.context`; the pages beyond
the first are added to the provider's quota counters too), at most `context.per_min` a minute, for at most
`context.max_s` seconds. A provider is used only while it has used less than HOUR_SHARE of its hourly budget and
DAY_SHARE of its daily one (`allow`). The minutes of a provider that keeps only recent ones (MINUTE_DEPTH: Yahoo,
about 30 days) stop at its limit, written in the row's note. The row is done when the cursor reaches the target, or
when the provider's history ends: an answer that starts late (coverage from its first bar), or MAX_EMPTY_1M empty
minute chunks in a row; a symbol no provider supports is done with a note. Only active instruments are
asked: a row left half way by an instrument taken out of the catalog (`instruments.liquidity`) stays as it is, counted
«sospeso» by `storico.status`, and resumes from its cursor if the instrument comes back. Errors leave the row pending with the last
error as note (retried in a later pass, after the others). Between steps the pass gives way to this process's live
writes (`_yield_live`), and its transactions do not wait for the disk flush (`store.relaxed`).

A daily row's second chance (06/12/2026: on 03/12 a night with Alpaca's IEX feed, history from 27/07/2020, closed 341
rows as «the provider's history ends here», and Yahoo, skipped for its hourly share, could not answer for the older
years): a daily row done short of its target gets a probe day (`probe_on`). From that day (`_probe`, at the start of
a pass, at most one row per PROBE_CALLS requests of the pass) it is pending again from its first stored bar, and its
step asks every provider for the window before that bar (the router's walk: the first complete answer, else the
widest). Older bars from the row's own provider (a better feed) are added; older bars from another provider are not
joined to the stored series: Alpaca's daily bars were raw until 08/12/2026 (no `adjustment`; the series stored then
were taken again split-adjusted by `storico.adjust`), Yahoo's are split-adjusted, and two providers' closes never
quite agree. The whole series, [target, today), is taken from that provider alone (`_whole`, router `only`) in
place of the stored one: one provider per daily series (the evening refresh's last REFRESH_DAYS bars apart). A done
row whose stored series has a seam (`_seams`: two providers' consecutive closes more than SEAM_SHARE apart, left by
earlier nights) is taken whole from the split-adjusted provider (ADJUSTED_1D, Yahoo), never from a raw one: when Yahoo
cannot be asked the seam stays and the row is probed soon. A replacement (`_whole`) is atomic (the step's
transaction), leaves today's bar alone (only bars before today's UTC midnight; the backfill runs in the night window
and at weekends, when no daily bar of the catalog is forming), and is refused, counting as a probe that found nothing,
when the new series is shorter than the stored one, has more jumps, or another price level; only the days whose bars
change are sent again. A crypto series keeps its provider (Binance's and Kraken's days and volumes are not Yahoo's):
deepened by its own provider only. The next probe: PROBE_SOON when a provider was not asked (quota:
Yahoo's hourly share is often taken by the live requests), else PROBE, doubled by every probe in a row that found
nothing older (`empty_chunks`), up to PROBE_DOUBLINGS times (1, 2, 4, 8 days; 7, 14, 28, 56 days): a probe costs one
request per provider of the class (US: Alpaca, Yahoo, eToro), so the catalog's probes stay at a few hundred requests
a day.

Evening refresh (`refresh_pass`): once per Rome day, the last REFRESH_DAYS daily bars of every active instrument (the
day just closed, late corrections), up to END_LAG ago (the consolidated feed is free for bars 15 minutes old), in
batches of BATCH_REFRESH symbols where the first provider takes many at once, one by one otherwise. A stored close
that differs by more than ADJUST_SHARE from the new one (a split or an adjusted history) drops the symbol's daily
history and restarts its backfill.

Days whose bars change here are marked `stale` in `storico_sends` (sent again to Sestante with a higher version; a
1m day at most once a night, `neurograph.plan`).
Nothing here places or changes an order."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata import quota
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.storico import context, store
from smtrading.storico.models import PriceBackfill
from smtrading.storico.writer import count_rows

log = logging.getLogger("smtrading.storico")

YEARS_1D = 40  # «as far back as there is»: each row ends at the first bar a provider has
BATCH_YEARS_1D = 10  # the batch of the daily rows never started asks the recent years (the rest one by one)
DAYS_1M = 365
DAYS_1M_TRACKED = 5 * 365  # the symbols the price stream follows
DEEPER = timedelta(days=30)  # a target older than a row's by this much reopens it (`_deepen`)
PROBE = timedelta(days=7)  # a daily row done short of its target is asked again for older bars after this (`_probe`)
PROBE_SOON = timedelta(days=1)  # ... after this when a provider was not asked (its quota) or did not answer
PROBE_DOUBLINGS = 3  # a probe that finds nothing older doubles the wait, up to 8 times PROBE (56 days)
PROBE_CALLS = 20  # at most one probe per PROBE_CALLS requests of a pass (15 in a night pass)
PROBE_NOTE = "nuova prova: storia più vecchia?"
SEAM_SHARE = Decimal("0.2")  # two providers' closes this far apart on consecutive days: a seam (`_seams`)
WHOLE_SLACK = timedelta(days=7)  # a whole series may start this much later than the stored one (`_whole`)
WHOLE_SHARE = 0.99  # ... must have this share of the stored days
WHOLE_RECENT = timedelta(days=400)  # ... and every stored day of this last stretch
LEVEL_DAYS = 20  # ... and its last closes shared with the stored series within ADJUST_SHARE of them
# never takes a series holding Yahoo's bars whole: daily closes as traded until 08/12/2026 (every split a jump; since
# then asked split-adjusted, `adjustment=split`), and Yahoo goes deeper
RAW_1D = ("alpaca",)
ADJUSTED_1D = "yahoo"  # split-adjusted daily closes: seams are repaired from it
CHUNK_1M = timedelta(days=7)
MAX_EMPTY_1M = 3
MINUTE_DEPTH = {"yahoo": timedelta(days=29)}  # providers that keep only the recent minutes (Yahoo: 30 days)
# the minute rows whose history is lost day by day while they wait (their provider keeps only the recent minutes;
# a row not started yet: the classes whose minutes only such a provider gives, Europe from Yahoo) get this share of
# a pass's requests first (04/12/2026: the US batches took every request and the European rows lost a day a night)
SHALLOW_CLASSES = ("eu_equity",)
SHALLOW_SHARE = 0.25
REFRESH_DAYS = 7
END_LAG = timedelta(minutes=16)  # the evening refresh ends this long ago (the consolidated feed's free delay)
ADJUST_SHARE = Decimal("0.02")
HOUR_SHARE = 0.5
DAY_SHARE = 0.25
NOTE_MAX = 300
BATCH_1D = 20  # symbols per batch request of the daily backfill (10 years: about 2,500 bars each)
BATCH_1M = 16  # symbols per batch request of the minute backfill (a week: up to ~5,000 bars each, paged)
BATCH_SCAN = 400  # minute rows looked at for the batches of a pass
BATCH_MISSES = 2  # minute batches answering nothing before the batches of the pass stop (provider trouble)
BATCH_REFRESH = 200  # symbols per batch request of the evening refresh (REFRESH_DAYS bars each)
LIQ_DAYS = 30
YIELD_QUEUE = 20_000  # rows waiting in this process's live writers: the backfill waits a little
YIELD_S, YIELD_MAX = 1.0, 5
SKIP_MAX = 2_000  # rows skipped for their providers' quota in one pass before it stops
TF = {"1d": Timeframe.d1, "1m": Timeframe.m1}


def target_of(kind: str, now: datetime, followed: bool = False) -> datetime:
    if kind == "1d":
        return _day_start(now) - timedelta(days=round(365.25 * YEARS_1D))
    return _day_start(now) - timedelta(days=DAYS_1M_TRACKED if followed else DAYS_1M)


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
    """The «storico» days of [lo, hi] already confirmed by Sestante are sent again (higher version)."""
    await session.execute(text(
        "UPDATE storico_sends SET status = 'stale' WHERE tipo = :k AND giorno >= :a AND giorno <= :b "
        "AND status = 'confirmed'"), {"k": kind, "a": lo.date(), "b": hi.date()})


async def followed_symbols(redis: Any) -> set[str]:
    """The symbols the price stream follows (`md:tracked`): their minutes come first and go deeper. Empty without
    Redis (CLI, tests) or when unreadable."""
    if redis is None:
        return set()
    from smtrading.marketdata.streaming import tracked_symbols
    try:
        return set(await tracked_symbols(redis))
    except Exception:
        log.warning("storico: tracked symbols unreadable, no priority now", exc_info=True)
        return set()


async def seed(session: AsyncSession, now: datetime, followed: set[str] | None = None) -> int:
    """A 1d and a 1m backfill row per active instrument (new instruments included), then the deeper targets
    (`_deepen`). Returns the rows added."""
    followed = followed or set()
    syms = (await session.scalars(select(Instrument.symbol).where(Instrument.active.is_(True)))).all()
    rows = [{"symbol": s, "kind": k, "target_ts": target_of(k, now, s in followed)} for s in syms
            for k in store.KINDS]
    added = 0
    for i in range(0, len(rows), 1000):
        result = await session.execute(insert(PriceBackfill).values(rows[i:i + 1000]).on_conflict_do_nothing())
        added += int(getattr(result, "rowcount", 0) or 0)
    await _deepen(session, now, followed)
    return added


_DEEPEN = """
UPDATE price_backfill SET target_ts = :t, note = CASE WHEN status = 'done' THEN NULL ELSE note END,
    status = 'pending'
WHERE kind = :k AND target_ts > :limit {only}
  AND (status = 'pending' OR (cursor_ts IS NOT NULL AND cursor_ts <= target_ts))
"""


async def _deepen(session: AsyncSession, now: datetime, followed: set[str]) -> None:
    """Rows whose target is shallower than today's by more than DEEPER get today's: a pending row simply goes on, a
    row done at its old target (not at the end of the provider's history) starts again from where it stopped."""
    t = target_of("1d", now)
    await session.execute(text(_DEEPEN.format(only="")), {"t": t, "k": "1d", "limit": t + DEEPER})
    if followed:
        t = target_of("1m", now, True)
        await session.execute(text(_DEEPEN.format(only="AND symbol = ANY(:s)")),
                              {"t": t, "k": "1m", "limit": t + DEEPER, "s": sorted(followed)})


_LIQ = "SELECT symbol, avg(close * COALESCE(volume, 0)) AS liq FROM bars_1d WHERE day >= :since GROUP BY symbol"
_DUE = """
SELECT b.symbol, b.kind, i.asset_class, b.cursor_ts, b.target_ts, b.provider
FROM price_backfill b
JOIN instruments i ON i.symbol = b.symbol AND i.active
LEFT JOIN {liq} l ON l.symbol = b.symbol
WHERE b.status = 'pending' {kind} {shallow}
ORDER BY b.kind, (b.symbol = ANY(:followed)) DESC, (b.note IS NOT NULL), l.liq DESC NULLS LAST, b.calls, b.symbol
LIMIT :n
"""


_SHALLOW = ("AND b.kind = '1m' AND (b.provider = ANY(:sp) "
            "OR (b.provider IS NULL AND CAST(i.asset_class AS TEXT) = ANY(:sc)))")


def _since(now: datetime) -> date:
    return (now - timedelta(days=LIQ_DAYS)).date()


class Liquidity:
    """The liquidity of the order (`_LIQ`: a read of the year's daily partition, about 250 ms and 130 MB) for one
    pass: read once, and again only after daily bars were written (`stale`), since the minutes' order reads the
    daily bars the pass itself stores (revisione velocità 15/12/2026: it was read for every group of 50 rows)."""

    def __init__(self) -> None:
        self._value: tuple[list[str], list[Any]] | None = None

    async def get(self, session: AsyncSession, now: datetime) -> tuple[list[str], list[Any]]:
        if self._value is None:
            rows = (await session.execute(text(_LIQ), {"since": _since(now)})).all()
            self._value = ([r.symbol for r in rows], [r.liq for r in rows])
        return self._value

    def stale(self) -> None:
        self._value = None


async def due_rows(session: AsyncSession, now: datetime, followed: set[str], limit: int,
                   kind: str | None = None, shallow: bool = False, liquidity: Liquidity | None = None) -> list[Any]:
    """The pending rows of active instruments in the order of the pass (see the module docstring); `shallow`: only
    the minute rows of a provider that keeps only the recent minutes (`SHALLOW_CLASSES` for the rows not started);
    `liquidity`: the pass's (else read now)."""
    params: dict[str, Any] = {"followed": sorted(followed), "n": int(limit)}
    if liquidity is None:
        liq, params["since"] = f"({_LIQ})", _since(now)
    else:
        liq = "unnest(CAST(:ls AS varchar[]), CAST(:lv AS numeric[])) AS l(symbol, liq)"
        params["ls"], params["lv"] = await liquidity.get(session, now)
    where = extra = ""
    if kind is not None:
        where, params["k"] = "AND b.kind = :k", kind
    if shallow:
        extra = _SHALLOW
        params["sp"], params["sc"] = sorted(MINUTE_DEPTH), list(SHALLOW_CLASSES)
    return list((await session.execute(text(_DUE.format(liq=liq, kind=where, shallow=extra)), params)).all())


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


async def _yield_live() -> None:
    """Let the live writes of this process go first: wait a little while its writers have a long queue."""
    from smtrading.storico import runtime
    rt = runtime.current()
    for _ in range(YIELD_MAX):
        if rt is None or rt.ticks.queued() + rt.bars.queued() < YIELD_QUEUE:
            break
        await asyncio.sleep(YIELD_S)
    await asyncio.sleep(0)


def _room(out: PassResult, calls: int) -> bool:
    ctx = context.current()
    return out.calls < calls and not (ctx is not None and ctx.expired())


async def _charge(out: PassResult, counted: int, redis: Any) -> None:
    """Account the requests of a router call: `counted` as the router counted them, or the HTTP requests the
    providers made (pages) when more; the pages beyond the first go to the providers' quota counters too."""
    ctx = context.current()
    total = counted
    if ctx is not None:
        by = ctx.take()
        total = max(counted, sum(by.values()))
        if redis is not None:
            for provider, n in by.items():
                if n > 1:
                    await quota.count(redis, provider, n - 1)
        await ctx.pace(total)
    out.calls += total
    await _yield_live()


def _skipped(ans: Any) -> bool:
    """No provider was asked: every one was skipped for its quota share."""
    return ans is not None and ans.bars is None and bool(ans.skipped) and not ans.errors


def _depth_note(provider: str, depth: timedelta) -> str:
    return _note(f"{provider} dà i minuti solo degli ultimi {depth.days + 1} giorni: più indietro non c'è")


async def _step(session: AsyncSession, router: Any, row: PriceBackfill, now: datetime, allow, out: PassResult,
                redis: Any, ans: Any = None, lo: datetime | None = None) -> Any:
    """One backfill step of `row`; `ans` is the batch answer of its chunk [lo, cursor) when there is one (no call
    then). Returns the answer (None: nothing asked). A daily row done is then settled (`_settle_daily`)."""
    before = row.bars
    ans, soon, whole = await _advance(session, router, row, now, allow, out, redis, ans, lo)
    if row.kind == "1d" and row.status == "done":
        await _settle_daily(session, router, row, now, allow, out, redis,
                            soon=soon or (ans is not None and ans.rate_limited), wrote=row.bars > before,
                            seams=not whole)
    return ans


async def _advance(session: AsyncSession, router: Any, row: PriceBackfill, now: datetime, allow, out: PassResult,
                   redis: Any, ans: Any, lo: datetime | None) -> tuple[Any, bool, bool]:
    """The step itself: (the answer, the row to be probed again soon, a whole series asked)."""
    await store.relaxed(session)
    kind = row.kind
    hi = row.cursor_ts or _day_start(now)
    if lo is None:
        lo = row.target_ts if kind == "1d" else max(row.target_ts, hi - CHUNK_1M)
    depth = MINUTE_DEPTH.get(row.provider or "") if kind == "1m" else None
    floor = _day_start(now) - depth if depth is not None else None
    if hi <= row.target_ts:
        row.status = "done"
        return None, False, False
    if floor is not None and depth is not None:
        if hi <= floor:  # the provider keeps no older minutes: done, not asked again and again
            row.status, row.note = "done", _depth_note(row.provider or "", depth)
            out.done += 1
            return None, False, False
        lo = max(lo, floor)
    if ans is None:
        ans = await router.history_bars(row.symbol, TF[kind], lo, hi, allow=allow)
        await _charge(out, 0 if _skipped(ans) else 1, redis)
    row.calls += 1
    row.updated_at = now
    if ans.bars is None:
        if ans.unsupported and not ans.errors and not ans.skipped:
            row.status, row.note = "done", "nessun fornitore ha questo simbolo"
            out.done += 1
        elif ans.errors and not ans.rate_limited:
            row.note = _note("; ".join(f"{k}: {v}" for k, v in sorted(ans.errors.items())))
            out.errors += 1
        return ans, False, False
    bars = [b for b in ans.bars if lo <= b.ts < hi]
    if kind == "1d" and bars and row.provider is not None and row.cursor_ts is not None \
            and ans.provider != row.provider:
        # older bars from another provider: not joined to the stored series (Alpaca's closes, raw until 08/12/2026,
        # and Yahoo's split-adjusted ones never quite agree), the whole series from it instead; a crypto series keeps
        # its provider (Binance's and Kraken's days and volumes are not Yahoo's): nothing older for it
        out.done += 1
        if await _crypto(session, row.symbol):
            row.status, row.empty_chunks = "done", row.empty_chunks + 1
            row.note = _note(f"storia del fornitore {row.provider} dal {hi:%d/%m/%Y}")
            return ans, False, False
        written, limited = await _whole(session, router, row, now, allow, out, redis, ans.provider or "")
        if not written:  # nothing written: probed again
            row.status = "done"
            row.note = _note(f"storia del fornitore {row.provider} dal {hi:%d/%m/%Y}")
        return ans, limited, True
    if bars or kind == "1m":  # a daily row keeps the provider of its bars
        row.provider = ans.provider
    if bars:
        n = await store.write_bars(session, kind, store.bar_rows(row.symbol, ans.provider or "", bars))
        row.bars += n
        out.bars += n
        await count_rows(redis, kind, n)
        await mark_stale(session, kind, lo, hi)
    limit = MINUTE_DEPTH.get(ans.provider or "") if kind == "1m" else None
    if ans.complete:
        await store.add_coverage(session, row.symbol, kind, lo, hi)
        row.cursor_ts, row.empty_chunks = lo, 0
        if lo <= row.target_ts:
            row.status, row.note = "done", None
            out.done += 1
        elif limit is not None and lo <= _day_start(now) - limit:
            row.status, row.note = "done", _depth_note(ans.provider or "", limit)
            out.done += 1
        return ans, False, False
    if bars:  # the provider's history starts inside the chunk
        first = min(b.ts for b in bars)
        await store.add_coverage(session, row.symbol, kind, first, hi)
        row.cursor_ts, row.status = first, "done"
        row.note = (_depth_note(ans.provider or "", limit) if limit is not None
                    else _note(f"storia del fornitore {ans.provider} dal {first:%d/%m/%Y}"))
        out.done += 1
        return ans, False, False
    row.empty_chunks += 1  # nothing in the chunk: a holiday, or the end of the provider's history
    if kind == "1m":
        row.cursor_ts = lo
    else:  # the daily history stops at its first bar (the probes ask before it)
        row.cursor_ts = hi
    if kind == "1d" or row.empty_chunks >= MAX_EMPTY_1M:
        row.status = "done"
        row.note = _note(f"fine della storia del fornitore ({ans.provider})") if row.bars == 0 or kind == "1m" \
            else _note(f"storia del fornitore {row.provider} dal {hi:%d/%m/%Y}")
        out.done += 1
    return ans, False, False


_SEAMS = """
SELECT count(*) FROM (
    SELECT close, provider, lag(close) OVER w AS pc, lag(provider) OVER w AS pp
    FROM bars_1d WHERE symbol = :s AND provider <> :t WINDOW w AS (ORDER BY day)) x
WHERE pp <> provider AND pc > 0 AND abs(close / pc - 1) > :j
"""


async def _seams(session: AsyncSession, symbol: str) -> bool:
    """The stored daily series passes from a provider to another with a close more than SEAM_SHARE away from the
    previous one (e.g. Yahoo's split-adjusted years joined to Alpaca's raw ones)."""
    return bool(await session.scalar(text(_SEAMS), {"s": symbol, "t": store.TICKS, "j": SEAM_SHARE}))


async def _crypto(session: AsyncSession, symbol: str) -> bool:
    return await session.scalar(select(Instrument.asset_class).where(Instrument.symbol == symbol)) \
        == AssetClass.crypto


def _jumps(closes: dict[date, Decimal], since: date) -> int:
    """Consecutive closes from `since` on more than SEAM_SHARE apart."""
    days = sorted(d for d in closes if d >= since)
    return sum(1 for a, b in pairwise(days)
               if closes[a] > 0 and abs(closes[b] / closes[a] - 1) > SEAM_SHARE)


def _refusal(old: dict[date, Any], new: dict[date, Any], end: datetime) -> str | None:
    """Why a whole series `new` may not replace the stored one `old` (days -> bars): None when it may."""
    if not old:
        return None
    first, last = min(old), max(old)
    if max(new) < last:
        return "finisce prima di quella salvata"
    if min(new) > first + WHOLE_SLACK:
        return "comincia dopo quella salvata"
    recent = store.day_of(end) - WHOLE_RECENT
    if any(d not in new for d in old if d >= recent):
        return "giorni recenti mancanti"
    if sum(1 for d in old if d in new) < WHOLE_SHARE * len(old):
        return "giorni mancanti"
    oc = {d: Decimal(r.close) for d, r in old.items()}
    nc = {d: Decimal(b.close) for d, b in new.items()}
    if _jumps(nc, first) > _jumps(oc, first):
        return "salti di prezzo in più"
    common = sorted(d for d in old if d in new)
    after = 0  # the shared days after the last jump of either series (a split in the window)
    for i in range(1, len(common)):
        a, b = common[i - 1], common[i]
        if any(c[a] > 0 and abs(c[b] / c[a] - 1) > SEAM_SHARE for c in (oc, nc)):
            after = i
    tail = common[after:][-LEVEL_DAYS:]
    if not tail or any(oc[d] <= 0 or abs(nc[d] / oc[d] - 1) > ADJUST_SHARE for d in tail):
        return "livello dei prezzi diverso"
    return None


def _same(r: Any, b: Bar) -> bool:
    return (Decimal(r.open), Decimal(r.high), Decimal(r.low), Decimal(r.close), Decimal(r.volume or 0)) == \
        (b.open, b.high, b.low, b.close, b.volume or Decimal(0))


async def mark_stale_days(session: AsyncSession, kind: str, days: list[date]) -> None:
    """These «storico» days, already confirmed by Sestante, are sent again (higher version)."""
    for i in range(0, len(days), 5000):
        await session.execute(text(
            "UPDATE storico_sends SET status = 'stale' WHERE tipo = :k AND giorno = ANY(CAST(:d AS date[])) "
            "AND status = 'confirmed'"), {"k": kind, "d": days[i:i + 5000]})


def changed_days(old: dict[date, Any], new: dict[date, Bar]) -> list[date]:
    """The days whose bar a whole series `new` changes in the stored one `old` (days -> rows/bars): gone, new or
    different."""
    return sorted({d for d in old if d not in new} | {d for d, b in new.items() if d not in old or not _same(old[d], b)})


async def replace_daily(session: AsyncSession, symbol: str, provider: str, bars: list[Bar], *, since: datetime,
                        first: datetime, end: datetime, changed: list[date], redis: Any) -> int:
    """The stored daily bars of [since, end) replaced by `bars` of `provider` (not committed; the bars older than
    `since` kept), covered from `first`, the `changed` days sent again to Sestante. Returns the bars written."""
    await store.drop_history(session, symbol, "1d", before=end, since=since)
    n = await store.write_bars(session, "1d", store.bar_rows(symbol, provider, bars))
    await count_rows(redis, "1d", n)
    await store.add_coverage(session, symbol, "1d", first, end)
    await mark_stale_days(session, "1d", changed)
    return n


async def _whole(session: AsyncSession, router: Any, row: PriceBackfill, now: datetime, allow, out: PassResult,
                 redis: Any, provider: str) -> tuple[bool, bool]:
    """The whole daily series of the row's symbol, [target, today), from `provider` alone, in place of the stored
    one (one provider per daily series: no seam). Returns (written, not asked or refused for its quota).

    Safe by construction: the stored bars are deleted and the new ones written in the step's transaction (one
    commit, by the caller), only before `end` (today's UTC midnight: today's bar is never touched; the backfill runs
    in the night window, when no daily bar of the catalog is forming, and at weekends), and only when the new series
    may replace the stored one (`_refusal`): not shorter (last day, first bar at most WHOLE_SLACK later, every day of
    the last WHOLE_RECENT, WHOLE_SHARE of all), without more jumps than the stored one from its first day, and at
    its price level (the last LEVEL_DAYS shared closes after the last jump within ADJUST_SHARE). A raw provider
    (RAW_1D) never replaces a series holding split-adjusted bars (ADJUSTED_1D). A refusal counts as a probe that
    found nothing (`empty_chunks`). Only the days whose bars change are sent again to Sestante."""
    end = _day_start(now)
    stored = await store.read_bar_rows(session, row.symbol, "1d", row.target_ts, end, providers_only=True)
    if provider in RAW_1D and any(r.provider == ADJUSTED_1D for r in stored):
        log.info("storico: %s not taken whole from %s: raw closes over split-adjusted ones", row.symbol, provider)
        row.empty_chunks += 1
        return False, False
    ans = await router.history_bars(row.symbol, TF["1d"], row.target_ts, end, allow=allow, only=provider)
    await _charge(out, 0 if _skipped(ans) else 1, redis)
    row.calls += 1
    bars = [b for b in ans.bars or [] if row.target_ts <= b.ts < end]
    if not bars:
        return False, ans.rate_limited
    old = {r.day: r for r in stored}
    new = {store.day_of(b.ts): b for b in bars}
    why = _refusal(old, new, end)
    if why is not None:
        log.warning("storico: whole daily history of %s from %s refused (%s): kept", row.symbol, provider, why)
        row.empty_chunks += 1
        return False, False
    changed = changed_days(old, new)
    first = row.target_ts if ans.complete else min(b.ts for b in bars)
    n = await replace_daily(session, row.symbol, provider, bars, since=row.target_ts, first=first, end=end,
                            changed=changed, redis=redis)
    row.provider, row.cursor_ts, row.status, row.bars = provider, first, "done", row.bars + n
    row.note = None if ans.complete else _note(f"storia del fornitore {provider} dal {first:%d/%m/%Y} (serie intera)")
    out.bars += n
    log.info("storico: daily history of %s taken whole from %s (from %s, %d days changed)", row.symbol, provider,
             f"{first:%Y-%m-%d}", len(changed))
    return True, False


async def _settle_daily(session: AsyncSession, router: Any, row: PriceBackfill, now: datetime, allow,
                        out: PassResult, redis: Any, *, soon: bool, wrote: bool, seams: bool = True) -> None:
    """A daily row just done: a stored series with a seam (`seams`: not already asked whole in this step) is taken
    whole from the split-adjusted provider (ADJUSTED_1D; a crypto series: its own provider), else left as it is and
    probed soon when that provider could not be asked; a row short of its target gets its next probe (`probe_on`):
    PROBE_SOON when a provider was not asked (quota), else PROBE, doubled by every probe in a row that found nothing
    older (`empty_chunks`), at most PROBE_DOUBLINGS times."""
    if wrote:
        row.empty_chunks = 0
    if seams and await _seams(session, row.symbol):
        crypto = await _crypto(session, row.symbol)
        source = row.provider if crypto else ADJUSTED_1D
        if source:
            _, limited = await _whole(session, router, row, now, allow, out, redis, source)
            soon = soon or limited
    if row.cursor_ts is None or row.cursor_ts <= row.target_ts:
        row.probe_on = None
        return
    wait = (PROBE_SOON if soon else PROBE) * 2 ** min(row.empty_chunks, PROBE_DOUBLINGS)
    row.probe_on = (now + wait).date()


_PROBE = """
UPDATE price_backfill b SET status = 'pending', target_ts = :t, note = :note,
    cursor_ts = COALESCE((SELECT d.ts FROM bars_1d d WHERE d.symbol = b.symbol AND d.provider <> :ticks
                          ORDER BY d.day LIMIT 1), b.cursor_ts)
FROM (SELECT p.symbol FROM price_backfill p JOIN instruments i ON i.symbol = p.symbol AND i.active
      WHERE p.kind = '1d' AND p.status = 'done' AND p.probe_on <= :today
      ORDER BY p.probe_on, p.symbol LIMIT :n) due
WHERE b.symbol = due.symbol AND b.kind = '1d'
"""


async def _probe(session: AsyncSession, now: datetime, calls: int) -> int:
    """The daily rows done short of their target whose probe is due (`probe_on`) go on from their first stored bar,
    at most one per PROBE_CALLS requests of the pass (the ones reopened and not settled yet included: pending with a
    `probe_on`, whatever their note, of active instruments). Returns the rows reopened."""
    waiting = int(await session.scalar(
        select(func.count()).select_from(PriceBackfill)
        .join(Instrument, Instrument.symbol == PriceBackfill.symbol)
        .where(PriceBackfill.kind == "1d", PriceBackfill.status == "pending", PriceBackfill.probe_on.is_not(None),
               Instrument.active.is_(True))) or 0)
    n = max(1, calls // PROBE_CALLS) - waiting
    if n <= 0:
        return 0
    result = await session.execute(text(_PROBE), {
        "t": target_of("1d", now), "note": PROBE_NOTE, "ticks": store.TICKS, "today": now.date(), "n": n})
    return int(getattr(result, "rowcount", 0) or 0)




async def _apply_batch(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, allow,
                       out: PassResult, redis: Any, kind: str, answers: dict, hi: datetime, lo: datetime,
                       fresh: bool) -> None:
    """The complete answers of a batch request, row by row, if the row still waits for that chunk."""
    for sym, ans in answers.items():
        try:
            async with sessionmaker() as session:
                row = await session.get(PriceBackfill, (sym, kind), with_for_update=True)
                if row is None or row.status != "pending" or (row.cursor_ts or _day_start(now)) != hi \
                        or (fresh and row.cursor_ts is not None):
                    continue
                await _step(session, router, row, now, allow, out, redis, ans=ans, lo=lo)
                await session.commit()
        except Exception as e:
            log.warning("storico backfill %s %s (batch) failed: %s", sym, kind, type(e).__name__, exc_info=True)
            out.errors += 1


async def _batch_daily(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, allow,
                       out: PassResult, calls: int, redis: Any) -> None:
    """The daily rows never started, BATCH_1D symbols of one asset class per request (`history_bars_many`), for the
    last BATCH_YEARS_1D years, while calls are left. The symbols without a complete answer keep their row pending
    for the one-by-one steps; a class whose first provider takes no batch is left to them at once, and a batch that
    brings nothing ends the batches of the pass (provider trouble)."""
    many = getattr(router, "history_bars_many", None)
    if many is None:
        return
    async with sessionmaker() as session:
        todo = (await session.execute(
            select(PriceBackfill.symbol, Instrument.asset_class)
            .join(Instrument, Instrument.symbol == PriceBackfill.symbol)
            .where(PriceBackfill.kind == "1d", PriceBackfill.status == "pending",
                   PriceBackfill.cursor_ts.is_(None), PriceBackfill.calls == 0, Instrument.active.is_(True))
            .order_by(Instrument.asset_class, PriceBackfill.symbol))).all()
    hi = _day_start(now)
    lo = max(target_of("1d", now), hi - timedelta(days=round(365.25 * BATCH_YEARS_1D)))
    for chunk in _chunks(todo, BATCH_1D):
        if not _room(out, calls):
            return
        try:
            answers, requests = await many(chunk, TF["1d"], lo, hi, allow=allow)
        except Exception as e:
            log.warning("storico batch backfill failed: %s", type(e).__name__, exc_info=True)
            await _charge(out, 1, redis)
            out.errors += 1
            return
        await _charge(out, requests, redis)
        if requests and not answers:
            return
        await _apply_batch(sessionmaker, router, now, allow, out, redis, "1d", answers, hi, lo, fresh=True)


async def _batch_minutes(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, allow,
                         out: PassResult, calls: int, redis: Any, followed: set[str],
                         liq: Liquidity | None = None) -> None:
    """The first BATCH_SCAN minute rows of the pass's order, grouped by the chunk they wait for (asset class,
    cursor, target: rows started together move together), BATCH_1M symbols per request (`history_bars_many`;
    Alpaca pages a request of many symbols, every page counted). A group of one, a provider with a minutes limit
    (MINUTE_DEPTH) and the symbols not answered completely go one by one."""
    many = getattr(router, "history_bars_many", None)
    if many is None:
        return
    async with sessionmaker() as session:
        due = await due_rows(session, now, followed, BATCH_SCAN, kind="1m", liquidity=liq)
    groups: dict[tuple, list[str]] = {}
    for r in due:
        hi = r.cursor_ts or _day_start(now)
        if hi <= r.target_ts or (r.provider or "") in MINUTE_DEPTH:
            continue
        lo = max(r.target_ts, hi - CHUNK_1M)
        groups.setdefault((str(r.asset_class), hi, lo), []).append(r.symbol)
    misses = 0
    for (_, hi, lo), syms in groups.items():
        if len(syms) < 2:
            continue
        for i in range(0, len(syms), BATCH_1M):
            if not _room(out, calls):
                return
            chunk = syms[i:i + BATCH_1M]
            try:
                answers, requests = await many(chunk, TF["1m"], lo, hi, allow=allow)
            except Exception as e:
                log.warning("storico batch minutes failed: %s", type(e).__name__, exc_info=True)
                await _charge(out, 1, redis)
                out.errors += 1
                return
            await _charge(out, requests, redis)
            if not requests:
                break  # no batch provider for this class: one by one
            if not answers:
                misses += 1
                if misses >= BATCH_MISSES:
                    return
                continue
            await _apply_batch(sessionmaker, router, now, allow, out, redis, "1m", answers, hi, lo, fresh=False)


def _chunks(rows: list, size: int) -> list[list[str]]:
    """The symbols of (symbol, asset class) rows sorted by class, in chunks of `size` of one class each."""
    out: list[list[str]] = []
    for sym, cls in rows:
        if not out or len(out[-1]) >= size or out[-1][0] != cls:
            out.append([cls])
        out[-1].append(sym)
    return [c[1:] for c in out]


async def backfill_pass(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, *,
                        calls: int, redis: Any = None, out: PassResult | None = None) -> PassResult:
    out = out or PassResult()
    allow = make_allow(redis)
    followed = await followed_symbols(redis)
    async with sessionmaker() as session:
        await seed(session, now, followed)
        await _probe(session, now, calls)
        await session.commit()
    await _batch_daily(sessionmaker, router, now, allow, out, calls, redis)
    liq = Liquidity()  # after the daily batches: they write daily bars
    shallow_cap = min(calls, out.calls + max(1, int(calls * SHALLOW_SHARE)))
    await _one_by_one(sessionmaker, router, now, allow, out, shallow_cap, redis, followed, liq, shallow=True)
    await _batch_minutes(sessionmaker, router, now, allow, out, calls, redis, followed, liq)
    await _one_by_one(sessionmaker, router, now, allow, out, calls, redis, followed, liq)
    return out


async def _one_by_one(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, allow,
                      out: PassResult, calls: int, redis: Any, followed: set[str], liq: Liquidity | None = None, *,
                      shallow: bool = False) -> None:
    """The rows one by one in the pass's order (`due_rows`) until `calls` requests in all."""
    skip: set[tuple[str, str]] = set()
    liq = liq or Liquidity()
    while _room(out, calls) and len(skip) < SKIP_MAX:
        async with sessionmaker() as session:
            ids = [(r.symbol, r.kind) for r in await due_rows(
                session, now, followed, len(skip) + min(50, calls - out.calls), shallow=shallow, liquidity=liq)]
        ids = [i for i in ids if i not in skip]
        if any(k == "1d" for _, k in ids):  # the daily rows first: the minutes' order reads their liquidity
            ids = [i for i in ids if i[1] == "1d"]
            liq.stale()  # read again after these steps (they write daily bars)
        if not ids:
            break
        before, skipped_before = out.calls, len(skip)
        for sym, kind in ids:
            if not _room(out, calls):
                break
            try:
                async with sessionmaker() as session:
                    row = await session.get(PriceBackfill, (sym, kind), with_for_update=True)
                    if row is None or row.status != "pending":
                        continue
                    ans = await _step(session, router, row, now, allow, out, redis)
                    await session.commit()
                if _skipped(ans) or (ans is not None and ans.bars is None and ans.rate_limited):
                    skip.add((sym, kind))  # its providers are kept for the day: a later pass
            except Exception as e:
                log.warning("storico backfill %s %s failed: %s", sym, kind, type(e).__name__, exc_info=True)
                out.errors += 1
                await _charge(out, 1, redis)
        if out.calls == before and len(skip) == skipped_before:  # nothing asked, nothing skipped: done for now
            break


def _refresh_from(now: datetime) -> datetime:
    return _day_start(now) - timedelta(days=REFRESH_DAYS)


def _refresh_to(now: datetime) -> datetime:
    return now - END_LAG


async def _refresh_one(session: AsyncSession, router: Any, row: PriceBackfill, now: datetime, today: date, allow,
                       out: PassResult, redis: Any, ans: Any = None) -> None:
    """The evening refresh of one symbol; `ans` is its batch answer when there is one (no call then)."""
    await store.relaxed(session)
    lo = _refresh_from(now)
    if ans is None:
        ans = await router.history_bars(row.symbol, Timeframe.d1, lo, _refresh_to(now), allow=allow)
        await _charge(out, 0 if _skipped(ans) else 1, redis)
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
        row.status, row.cursor_ts, row.empty_chunks, row.probe_on = "pending", None, 0, None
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
    """The evening refresh of the daily bars, at most `calls` provider requests (a batch request counts as one,
    every page of it too)."""
    out = out or PassResult()
    allow = make_allow(redis)
    async with sessionmaker() as session:
        await seed(session, now, await followed_symbols(redis))
        await session.commit()
    await _refresh_batches(sessionmaker, router, now, today, allow, out, calls, redis)
    async with sessionmaker() as session:
        syms = (await session.scalars(
            select(PriceBackfill.symbol).where(PriceBackfill.kind == "1d")
            .where((PriceBackfill.refreshed_on.is_(None)) | (PriceBackfill.refreshed_on < today))
            .order_by(PriceBackfill.symbol).limit(max(calls - out.calls, 0)))).all()
    for sym in syms:
        if not _room(out, calls):
            break
        try:
            async with sessionmaker() as session:
                row = await session.get(PriceBackfill, (sym, "1d"), with_for_update=True)
                if row is None:
                    continue
                await _refresh_one(session, router, row, now, today, allow, out, redis)
                await session.commit()
        except SMTError as e:
            if e.code != ErrorCode.SYMBOL_NOT_FOUND:
                log.warning("storico refresh %s failed: %s", sym, e.code, exc_info=True)
                out.errors += 1
                await _charge(out, 1, redis)
                continue
            # 05/12: left out of the catalog (e.g. deactivated as too thin): nothing to refresh
            # tonight; tomorrow again, in case it comes back
            log.info("storico refresh %s: not in the active catalog, skipped today", sym)
            async with sessionmaker() as session:
                row = await session.get(PriceBackfill, (sym, "1d"), with_for_update=True)
                if row is not None:
                    row.refreshed_on = today
                await session.commit()
        except Exception as e:
            log.warning("storico refresh %s failed: %s", sym, type(e).__name__, exc_info=True)
            out.errors += 1
            await _charge(out, 1, redis)
    return out


async def _refresh_batches(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, today: date,
                           allow, out: PassResult, calls: int, redis: Any) -> None:
    """The rows due tonight in batches of BATCH_REFRESH symbols of one asset class (`history_bars_many`); the
    symbols left out stay due for the one-by-one refresh (as `_batch_daily`)."""
    many = getattr(router, "history_bars_many", None)
    if many is None:
        return
    async with sessionmaker() as session:
        todo = (await session.execute(
            select(PriceBackfill.symbol, Instrument.asset_class)
            .join(Instrument, Instrument.symbol == PriceBackfill.symbol)
            .where(PriceBackfill.kind == "1d", Instrument.active.is_(True))
            .where((PriceBackfill.refreshed_on.is_(None)) | (PriceBackfill.refreshed_on < today))
            .order_by(Instrument.asset_class, PriceBackfill.symbol))).all()
    for chunk in _chunks(todo, BATCH_REFRESH):
        if not _room(out, calls):
            return
        try:
            answers, requests = await many(chunk, Timeframe.d1, _refresh_from(now), _refresh_to(now), allow=allow)
        except Exception as e:
            log.warning("storico batch refresh failed: %s", type(e).__name__, exc_info=True)
            await _charge(out, 1, redis)
            out.errors += 1
            return
        await _charge(out, requests, redis)
        if requests and not answers:
            return
        for sym, ans in answers.items():
            try:
                async with sessionmaker() as session:
                    row = await session.get(PriceBackfill, (sym, "1d"), with_for_update=True)
                    if row is None or (row.refreshed_on is not None and row.refreshed_on >= today):
                        continue
                    await _refresh_one(session, router, row, now, today, allow, out, redis, ans=ans)
                    await session.commit()
            except Exception as e:
                log.warning("storico refresh %s (batch) failed: %s", sym, type(e).__name__, exc_info=True)
                out.errors += 1


async def refresh_left(session: AsyncSession, today: date) -> int:
    return int(await session.scalar(
        select(func.count()).select_from(PriceBackfill).where(PriceBackfill.kind == "1d")
        .where((PriceBackfill.refreshed_on.is_(None)) | (PriceBackfill.refreshed_on < today))) or 0)


async def reset_symbol(session: AsyncSession, symbol: str, kind: str, now: datetime) -> None:
    """Start the backfill of (symbol, kind) again (CLI, tests)."""
    await session.execute(update(PriceBackfill).where(PriceBackfill.symbol == symbol, PriceBackfill.kind == kind)
                          .values(status="pending", cursor_ts=None, empty_chunks=0, note=None,
                                  target_ts=target_of(kind, now)))
