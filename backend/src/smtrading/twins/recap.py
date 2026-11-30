"""The evening recap of the twins on Telegram (owner request 30/11): once per trading day,
after the last relevant close, one short system message (category `twins`), plain
Italian:

  🧪 Gemelli senza agenti — 30/11
  Oggi · originale (agenti) / gemello (regole):
  • Alpaca: +0,11% / 0,00% (gemello in liquidità)
  • eToro: +0,23% / −0,15% · gemello: 2 acquisti, 1 vendita
  Dall'inizio (30/11): Alpaca +0,11% / 0,00% · eToro … → agenti avanti di X punti in media

When (`due_at`, Rome date = the exchanges' date at their close): NYSE trades → its close
+ DELAY (after the twins' US evaluation at close + 30; on a half day after its early
close); only Europe trades (XETRA, MTA, EURONEXT_PARIS) → their last close + DELAY;
otherwise (weekends, days with no session) nothing. A worker down at that time sends it
when it comes back, the same local day; later the day is lost (never recovered).

«Oggi»: each value now against its value at the previous recap's time (the previous
trading day's close, from the equity snapshots); on the first day, and whenever the twin
started after it, from the twin's start like the cumulative. «Dall'inizio»: the fair
comparison of `twins.compare.comparison` (both from the twin's first snapshot). The twin's
trades are its fills of the local day; «in liquidità» when it holds no position.

Only active twins: not archived, original not archived and in a campaign `attiva` whose
dates include the day. Without one nothing is sent and nothing is claimed, so the recap
stops by itself when the twins are archived or the campaign is over. Idempotent per local
date (`job_runs`, job JOB, claimed in the transaction of the outbox row); sent only
while Telegram is ready (a paused configuration queues it paused, like every message)."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.activity.models import ActivityLevel
from smtrading.campaigns.models import Campaign, CampaignPortfolio
from smtrading.common.config import get_settings
from smtrading.engine.models import Fill, OrderSide
from smtrading.instruments.market_hours import session_on
from smtrading.jobs.runs import job_done, run_job_once
from smtrading.portfolios.models import Portfolio
from smtrading.telegram.config import is_ready, load_config
from smtrading.telegram.outbox import enqueue
from smtrading.telegram.render import split_message
from smtrading.twins.compare import change_pct, comparison, latest_values, value_at
from smtrading.twins.core import live_twins
from smtrading.worker.jobstate import job_tick

log = logging.getLogger("smtrading.twins.recap")

JOB = "twins.recap"
CATEGORY = "twins"
DELAY = timedelta(minutes=40)
US_MARKET = "NYSE"
EU_MARKETS = ("XETRA", "MTA", "EURONEXT_PARIS")
ACTIVE = "attiva"
TICK_S = 60
_LOOKBACK_DAYS = 15
_PP = Decimal("0.01")


def _close(market: str, day: date) -> datetime | None:
    try:
        s = session_on(market, day)
    except ValueError:  # outside the calendar's window
        return None
    return s[1] if s is not None else None


def due_at(day: date) -> datetime | None:
    """When the recap of `day` is due (UTC), None when no exchange trades that day."""
    us = _close(US_MARKET, day)
    if us is not None:
        return us + DELAY
    eu = [c for m in EU_MARKETS if (c := _close(m, day)) is not None]
    return max(eu) + DELAY if eu else None


def previous_recap(day: date) -> tuple[date, datetime] | None:
    """The last trading day before `day` and its recap time."""
    d = day
    for _ in range(_LOOKBACK_DAYS):
        d -= timedelta(days=1)
        at = due_at(d)
        if at is not None:
            return d, at
    return None


def pct(v: Decimal | None) -> str:
    """«+0,11%», «−0,15%», «0,00%», «n.d.» (pure)."""
    if v is None:
        return "n.d."
    sign = "+" if v > 0 else "−" if v < 0 else ""
    return f"{sign}{abs(v):.2f}%".replace(".", ",")


def _trades(buys: int, sells: int) -> str:
    out = []
    if buys:
        out.append(f"{buys} {'acquisto' if buys == 1 else 'acquisti'}")
    if sells:
        out.append(f"{sells} {'vendita' if sells == 1 else 'vendite'}")
    return ", ".join(out)


def _gap_line(gaps: list[Decimal]) -> str:
    if not gaps:
        return ""
    mean = (sum(gaps) / len(gaps)).quantize(_PP, rounding=ROUND_HALF_UP)
    if mean == 0:
        return " → agenti e regole pari in media"
    who = "agenti" if mean > 0 else "regole"
    return f" → {who} avanti di {abs(mean):.2f} punti in media".replace(".", ",")


def render(day: date, rows: list[dict[str, Any]], since: date | None) -> str:
    """The message (pure). Each row: {name, day_o, day_t, cum_o, cum_t, buys, sells,
    cash}."""
    lines = [f"🧪 Gemelli senza agenti — {day:%d/%m}",
             "Oggi · originale (agenti) / gemello (regole):"]
    for r in rows:
        line = f"• {r['name']}: {pct(r['day_o'])} / {pct(r['day_t'])}"
        trades = _trades(r["buys"], r["sells"])
        if trades:
            line += f" · gemello: {trades}"
        if r["cash"]:
            line += " (gemello in liquidità)"
        lines.append(line)
    cum = " · ".join(f"{r['name']} {pct(r['cum_o'])} / {pct(r['cum_t'])}" for r in rows)
    gaps = [r["cum_o"] - r["cum_t"] for r in rows
            if r["cum_o"] is not None and r["cum_t"] is not None]
    start = f" ({since:%d/%m})" if since is not None else ""
    lines.append(f"Dall'inizio{start}: {cum}{_gap_line(gaps)}")
    return "\n".join(lines)


async def active_pairs(session: AsyncSession,
                       day: date) -> tuple[list[tuple[Portfolio, Portfolio]], date | None]:
    """(twin, original) of the active twins on `day` (see the module doc), by original
    name, and the earliest start date of their campaigns."""
    pairs = await live_twins(session)
    if not pairs:
        return [], None
    rows = (await session.execute(
        select(CampaignPortfolio.portfolio_id, Campaign.start_date)
        .join(Campaign, Campaign.id == CampaignPortfolio.campaign_id)
        .where(CampaignPortfolio.portfolio_id.in_([o.id for _, o in pairs]),
               Campaign.status == ACTIVE, Campaign.start_date <= day,
               Campaign.end_date >= day))).all()
    starts = {pid: s for pid, s in rows}
    active = sorted(((t, o) for t, o in pairs if o.id in starts),
                    key=lambda p: (p[1].name.lower(), p[1].name))
    return active, min(starts.values(), default=None)


async def build_recap(session: AsyncSession, day: date, now: datetime, *,
                      tz: str | None = None) -> str | None:
    """The recap of local date `day` at `now`, None without an active twin."""
    zone = ZoneInfo(tz or get_settings().tz)
    pairs, campaign_start = await active_pairs(session, day)
    if not pairs:
        return None
    originals = [o for _, o in pairs]
    comp = {r["id"]: r for r in await comparison(session, originals, campaign_start, now)}
    twin_ids = [t.id for t, _ in pairs]
    latest = await latest_values(session, [o.id for o in originals] + twin_ids, now)
    prev = previous_recap(day)
    begin = datetime.combine(day, time(0), zone).astimezone(UTC)
    fills = (await session.execute(
        select(Fill.portfolio_id, Fill.side, func.count())
        .where(Fill.portfolio_id.in_(twin_ids), Fill.created_at >= begin,
               Fill.created_at <= now)
        .group_by(Fill.portfolio_id, Fill.side))).all()
    count = {(pid, side): n for pid, side, n in fills}
    rows, starts = [], []
    for twin, original in pairs:
        row = comp[str(original.id)]
        t = row["twin"] or {}
        since = t.get("since")
        if since is not None:
            starts.append(since)
        o_now = latest.get(original.id, (None, None))[0]
        t_now = latest.get(twin.id, (None, None))[0]
        if prev is not None and since is not None and prev[1] > since:
            o_from = await value_at(session, original.id, prev[1])
            t_from = await value_at(session, twin.id, prev[1])
            day_o, day_t = change_pct(o_from, o_now), change_pct(t_from, t_now)
        else:  # the first day: from the twin's start, as the cumulative
            day_o, day_t = row["change_pct"], t.get("change_pct")
        rows.append({
            "name": original.name, "day_o": day_o, "day_t": day_t,
            "cum_o": row["change_pct"], "cum_t": t.get("change_pct"),
            "buys": int(count.get((twin.id, OrderSide.buy), 0)),
            "sells": int(count.get((twin.id, OrderSide.sell), 0)),
            "cash": t.get("positions", 0) == 0,
        })
    first = min(starts).astimezone(zone).date() if starts else None
    return render(day, rows, first)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class TwinsRecap:
    """The worker job «twins recap»: a pass every TICK_S."""

    def __init__(self, sessionmaker: async_sessionmaker, *,
                 clock: Callable[[], datetime] = _utcnow, tz: str | None = None,
                 tick_s: float = TICK_S):
        self._sm = sessionmaker
        self._clock = clock
        self._tz = tz or get_settings().tz
        self._tick_s = tick_s
        self._done: str | None = None  # the local date known sent (or claimed elsewhere)

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("twins recap failed")
            await job_tick()  # «Salute del sistema»: last pass
            await asyncio.sleep(self._tick_s)

    async def tick(self) -> None:
        now = self._clock()
        day = now.astimezone(ZoneInfo(self._tz)).date()
        key = day.isoformat()
        if key == self._done:
            return
        due = due_at(day)
        if due is None or now < due:
            return
        async with self._sm() as session, session.begin():
            if await job_done(session, JOB, key):
                self._done = key
                return
            cfg = await load_config(session)
            if not is_ready(cfg):
                return  # not claimed: it goes out if Telegram is ready the same day
            text = await build_recap(session, day, now, tz=self._tz)
            if text is None:
                return  # no active twin: nothing sent, nothing claimed
            if await run_job_once(session, JOB, key):  # else another worker sent it
                for part, entities in split_message(text):
                    await enqueue(session, source="system", category=CATEGORY,
                                  level=ActivityLevel.info, text=part, entities=entities,
                                  cfg=cfg)
        self._done = key
