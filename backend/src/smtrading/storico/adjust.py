"""The daily series stored while Alpaca's bars were raw, taken again split-adjusted (one-off repair, 08/12/2026).

Until 08/12/2026 Alpaca's daily stock bars were asked without `adjustment` (Alpaca's default: raw), so a split stayed
in the stored daily history as a fake jump; since then they are asked split-adjusted (`adjustment=split`, as Yahoo's
`Close`). The evening refresh catches the splits of its last days (`backfill._refresh_one`), the backfill never asks
the older days again: about 57 daily series held by Alpaca alone still had a split as a jump.

`split_adjust` (operator command `smtrading storico-split-adjust`; a dry run unless `apply`) takes those series from
Alpaca again, whole and alone (router `only`, as the backfill's `_whole`), and replaces the stored one in one
transaction per symbol, under the same guards as the backfill's whole series (`backfill._refusal`: not shorter, every
day of the last WHOLE_RECENT, no more jumps, the same price level after the last jump; a split-adjusted refetch
legitimately changes the closes before the split and removes the jump, both allowed). Only the days whose bars change
are sent again to Sestante (`storico_sends` confirmed -> stale), so running it again changes nothing (idempotent).

Which series (`candidates`): of active non-crypto instruments, whose stored provider bars (tick-built ones apart) are
all Alpaca's (a series holding Yahoo's or another provider's bars is never asked: Yahoo is split-adjusted already, and
the backfill repairs the seams from Yahoo), with a jump (consecutive closes more than SEAM_SHARE apart; `every`: all
of them, for a split smaller than that), or the `symbols` named; a row whose backfill is still running (pending) is
left to it. Alpaca's bars come from the price history's feed (`HistoryContext`, SIP: the one the stored series came
from); if Alpaca refuses it the repair stops at once (IEX bars, from 2020 and with other volumes, are never compared
with SIP ones), and it does not start in the first END_LAG after UTC midnight (the series ends there: Alpaca's
free SIP feed is only for bars older than that). At most `per_min` requests a minute, the quota counted as the backfill's.
Nothing here places or changes an order."""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.instruments.models import AssetClass
from smtrading.storico import backfill, context, store
from smtrading.storico.models import PriceBackfill

log = logging.getLogger("smtrading.storico")

ALPACA = "alpaca"
PER_MIN = 60  # Alpaca allows 200 a minute: the rest for the live requests and the worker's passes

TO_FIX = "da correggere"  # dry run: the replacement would be written
FIXED = "corretta"
SAME = "già uguale"  # nothing changes: nothing written
REFUSED = "rifiutata"  # the backfill's guards refuse the replacement: kept
NO_ANSWER = "nessuna risposta"
NOT_ASKED = "non chiesto"  # quota share, or the repair stopped
NOT_ALPACA = "non solo alpaca"
CRYPTO = "criptovaluta"
BUSY = "recupero in corso"
MISSING = "senza riga 1d"

_CANDIDATES = f"""
WITH alpaca_only AS (
    SELECT b.symbol FROM bars_1d b JOIN instruments i ON i.symbol = b.symbol AND i.active
    WHERE b.provider <> :ticks AND i.asset_class <> '{AssetClass.crypto.value}'
    GROUP BY b.symbol HAVING bool_and(b.provider = :alpaca))
SELECT DISTINCT x.symbol FROM (
    SELECT b.symbol, b.close, lag(b.close) OVER (PARTITION BY b.symbol ORDER BY b.day) AS pc
    FROM bars_1d b JOIN alpaca_only a ON a.symbol = b.symbol WHERE b.provider <> :ticks) x
WHERE :every OR (x.pc > 0 AND abs(x.close / x.pc - 1) > :j)
ORDER BY x.symbol
"""


@dataclass
class Plan:
    symbol: str
    outcome: str
    stored: int = 0
    fetched: int = 0
    changed: list[date] = field(default_factory=list)
    jumps_before: int = 0
    jumps_after: int = 0
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"simbolo": self.symbol, "esito": self.outcome, "giorni_salvati": self.stored,
                "giorni_nuovi": self.fetched, "giorni_cambiati": len(self.changed),
                "primo_cambiato": self.changed[0].isoformat() if self.changed else None,
                "ultimo_cambiato": self.changed[-1].isoformat() if self.changed else None,
                "salti_prima": self.jumps_before, "salti_dopo": self.jumps_after, "motivo": self.reason}


@dataclass
class Report:
    apply: bool
    plans: list[Plan] = field(default_factory=list)
    calls: int = 0
    stopped: str | None = None

    def summary(self) -> dict[str, Any]:
        by: dict[str, int] = {}
        for p in self.plans:
            by[p.outcome] = by.get(p.outcome, 0) + 1
        moving = [p for p in self.plans if p.outcome in (TO_FIX, FIXED)]
        days = {d for p in moving for d in p.changed}
        return {"modo": "scrittura" if self.apply else "prova (nessuna scrittura)", "simboli": len(self.plans),
                "esiti": by, "giorni_cambiati": sum(len(p.changed) for p in moving),
                "giorni_da_rimandare": len(days), "richieste": self.calls, "fermata": self.stopped}


async def candidates(session: AsyncSession, *, every: bool = False) -> list[str]:
    """The active stock series held by Alpaca alone with a jump (`every`: all of them)."""
    return list((await session.scalars(text(_CANDIDATES), {
        "ticks": store.TICKS, "alpaca": ALPACA, "every": every, "j": backfill.SEAM_SHARE})).all())


async def _one(session: AsyncSession, router: Any, symbol: str, now: datetime, *, apply: bool, allow: Any,
               out: backfill.PassResult, redis: Any) -> Plan:
    row = await session.get(PriceBackfill, (symbol, "1d"), with_for_update=True)
    if row is None:
        return Plan(symbol, MISSING)
    if row.status != "done":
        return Plan(symbol, BUSY)
    if await backfill._crypto(session, symbol):
        return Plan(symbol, CRYPTO)
    end = backfill._day_start(now)
    stored = await store.read_bar_rows(session, symbol, "1d", row.target_ts, end, providers_only=True)
    if not stored or any(r.provider != ALPACA for r in stored):
        return Plan(symbol, NOT_ALPACA, stored=len(stored))
    old = {r.day: r for r in stored}
    first_day = min(old)
    plan = Plan(symbol, NOT_ASKED, stored=len(old),
                jumps_before=backfill._jumps({d: r.close for d, r in old.items()}, first_day))
    ans = await router.history_bars(symbol, backfill.TF["1d"], row.target_ts, end, allow=allow, only=ALPACA)
    await backfill._charge(out, 0 if backfill._skipped(ans) else 1, redis)
    ctx = context.current()
    if ctx is not None and ctx.feed_refused:
        return plan  # not SIP's bars: never compared (the caller stops)
    bars = [b for b in ans.bars or [] if row.target_ts <= b.ts < end]
    if not bars:
        plan.outcome = NOT_ASKED if ans.rate_limited else NO_ANSWER
        plan.reason = "; ".join(f"{k}: {v}" for k, v in sorted(ans.errors.items()))[:200] or None
        return plan
    new = {store.day_of(b.ts): b for b in bars}
    plan.fetched = len(new)
    plan.jumps_after = backfill._jumps({d: b.close for d, b in new.items()}, first_day)
    plan.reason = backfill._refusal(old, new, end)
    if plan.reason is not None:
        plan.outcome = REFUSED
        return plan
    plan.changed = backfill.changed_days(old, new)
    if not plan.changed:
        plan.outcome = SAME
        return plan
    if not apply:
        plan.outcome = TO_FIX
        return plan
    first = row.target_ts if ans.complete else min(b.ts for b in bars)
    n = await backfill.replace_daily(session, symbol, ALPACA, bars, since=row.target_ts, first=first, end=end,
                                     changed=plan.changed, redis=redis)
    row.provider, row.cursor_ts, row.updated_at = ALPACA, first, now
    row.bars, row.calls = row.bars + n, row.calls + 1
    plan.outcome = FIXED
    log.info("storico: daily history of %s taken again split-adjusted from alpaca (%d days changed, jumps %d -> %d)",
             symbol, len(plan.changed), plan.jumps_before, plan.jumps_after)
    return plan


async def split_adjust(sessionmaker: async_sessionmaker[AsyncSession], router: Any, now: datetime, *,
                       apply: bool = False, every: bool = False, symbols: list[str] | None = None,
                       limit: int | None = None, redis: Any = None, per_min: int | None = PER_MIN,
                       feed: str = context.SIP) -> Report:
    """The repair (a dry run unless `apply`): one transaction per symbol, committed only when `apply`."""
    report = Report(apply=apply)
    if now - backfill._day_start(now) < backfill.END_LAG:
        # the series ends at today's UTC midnight: a request ending less than END_LAG ago gets the live feed (IEX)
        report.stopped = "troppo vicino alla mezzanotte UTC (flusso SIP non ancora gratuito): riprovare tra poco"
        return report
    async with sessionmaker() as session:
        todo = sorted({s.strip().upper() for s in symbols if s.strip()}) if symbols \
            else await candidates(session, every=every)
    if limit is not None:
        todo = todo[:limit]
    out = backfill.PassResult()
    allow = backfill.make_allow(redis)
    ctx = context.HistoryContext(feed=feed, per_min=per_min)
    with context.use(ctx):
        for symbol in todo:
            if report.stopped:
                report.plans.append(Plan(symbol, NOT_ASKED, reason="riparazione fermata"))
                continue
            async with sessionmaker() as session:
                plan = await _one(session, router, symbol, now, apply=apply, allow=allow, out=out, redis=redis)
                if ctx.feed_refused:
                    report.stopped = f"alpaca ha rifiutato il flusso {feed}: {ctx.feed_refused}"[:300]
                    plan.reason = "riparazione fermata"
                    await session.rollback()
                elif apply and plan.outcome == FIXED:
                    await session.commit()
                else:
                    await session.rollback()
            report.plans.append(plan)
    report.calls = out.calls
    return report

