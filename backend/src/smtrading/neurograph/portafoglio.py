"""The nightly portfolio file for Sestante («portafoglio»): what the decision / order / fill files do not say, needed to
compare the agents with their twins net of the LLM costs, and to measure the portfolio's risk (stress, concentration).

One file per Rome day, the exported portfolios only (`neurograph_portfolio_ids`, twins included, with the same `ambito`).
Four kinds of row, told apart by `riga`:
- "valore": a portfolio at the end of the day: the last equity snapshot before midnight (`ts`: how old it is), and
  `versamenti`, the net external flows of the day per currency (deposits less withdrawals): not gains, not losses.
  A portfolio without a snapshot that day has no row.
- "costo": the cost (USD) of one Paperclip agent on one day, as read by the Paperclip reader. The cost of a day can still
  grow after midnight: every file carries the COST_DAYS days up to its own and Sestante keeps the newest.
- "posizione": an open position AT THE SENDING TIME (`rilevata`), only in the file of yesterday: the table keeps no past.
- "prezzi": for each fill of the day reported by a broker (its row carries no bid / ask), the 1-minute bars from 2 minutes
  before to 6 after the order reached the broker and the fill: what the execution cost can be measured on. From
  SMTrading's own router, at night; a symbol without bars has no row, the file is sent anyway.

Same contract as the nightly export (sender.py). `run_portafoglio` runs from the worker every CHECK_S, only from SEND_AT to
SEND_UNTIL (Rome); at most DAYS_PER_PASS days, yesterday first. A day is marked done in `job_runs` (JOB, the day) only once
Sestante confirmed it. No key = off. Nothing here places or changes an order.
"""

import logging
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from smtrading.brokers.models import BrokerLink
from smtrading.common.config import get_settings
from smtrading.common.logsetup import register_secret
from smtrading.engine.models import Fill, Order
from smtrading.flow import pulses
from smtrading.instruments.models import Instrument
from smtrading.jobs.runs import run_job_once
from smtrading.ledger.models import Account, AccountKind, Journal, JournalLine, JournalType
from smtrading.marketdata.types import Timeframe
from smtrading.neurograph.export import SCHEMA, _num, _portfolio, _scope, _ts, _val, day_bounds
from smtrading.neurograph.indirizzo import risolvi
from smtrading.neurograph.sender import CONFIRMED, MAX_BODY, _key, _post, body_of
from smtrading.paperclip.models import AgentCostDay
from smtrading.portfolios.models import Portfolio, neurograph_portfolio_ids
from smtrading.positions.models import Position, holds_a_lot
from smtrading.risk.models import EquitySnapshot, JobRun

log = logging.getLogger("smtrading.neurograph")

JOB, KIND, VERSION = "neurograph portafoglio", "portafoglio", 1
FIRST_DAY = date(2026, 11, 23)  # the campaign's first day
SEND_AT, SEND_UNTIL = time(1, 0), time(7, 0)  # Rome
DAYS_PER_PASS = 10
COST_DAYS = 7
BEFORE, AFTER = timedelta(minutes=2), timedelta(minutes=6)
MAX_PRICES = 100  # fills per file: a bound on the requests of one pass
CHECK_S = 300
ROME = ZoneInfo("Europe/Rome")


async def _portfolios(session: AsyncSession) -> list[tuple[Portfolio, dict]]:
    """(portfolio, the fields every row of it starts with)."""
    original = aliased(Portfolio)
    rows = (await session.execute(
        select(Portfolio, original.code, original.name, BrokerLink.kind)
        .outerjoin(original, original.id == Portfolio.twin_of_id)
        .outerjoin(BrokerLink, BrokerLink.id == Portfolio.broker_link_id)
        .where(Portfolio.id.in_(neurograph_portfolio_ids())).order_by(Portfolio.name))).all()
    return [(p, {"schema": SCHEMA, "ambito": _scope(p.in_totals, p.twin_of_id, link_kind),
                 "gemello_di": _portfolio(code, name) if p.twin_of_id else None,
                 "portafoglio": _portfolio(p.code, p.name)}) for p, code, name, link_kind in rows]


async def _flows(session: AsyncSession, ids: list, start: datetime, end: datetime) -> dict:
    """portfolio id -> {currency: deposits less withdrawals} of [start, end), reversals included."""
    types, undone = (JournalType.DEPOSIT, JournalType.WITHDRAWAL), aliased(Journal)
    out: dict = {}
    for pid, ccy, amount in (await session.execute(
            select(Account.portfolio_id, Account.asset, func.sum(JournalLine.quantity))
            .join(JournalLine, JournalLine.account_id == Account.id)
            .join(Journal, Journal.id == JournalLine.journal_id)
            .outerjoin(undone, undone.id == Journal.reversed_journal_id)
            .where(Account.portfolio_id.in_(ids), Account.kind == AccountKind.cash,
                   or_(Journal.type.in_(types),
                       and_(Journal.type == JournalType.REVERSAL, undone.type.in_(types))),
                   Journal.created_at >= start, Journal.created_at < end)
            .group_by(Account.portfolio_id, Account.asset))).all():
        if amount:
            out.setdefault(pid, {})[ccy] = _num(amount)
    return out


async def _broker_fills(session: AsyncSession, start: datetime, end: datetime) -> list[tuple]:
    """(fill id, symbol, when the order reached the broker, when it was filled), the oldest first."""
    return [tuple(r) for r in (await session.execute(
        select(Fill.id, Fill.symbol, func.coalesce(Order.broker_sent_at, Order.created_at), Fill.created_at)
        .join(Order, Order.id == Fill.order_id)
        .where(Fill.portfolio_id.in_(neurograph_portfolio_ids()), Fill.source == "broker",
               Fill.created_at >= start, Fill.created_at < end)
        .order_by(Fill.created_at, Fill.id).limit(MAX_PRICES))).all()]


async def price_rows(router, fills: list[tuple]) -> list[dict]:
    """Called with no session open: the requests may be slow."""
    rows = []
    for fid, symbol, sent, filled in fills:
        bars: dict = {}
        for t in {sent, filled}:
            try:
                got = await router.get_bars(symbol, Timeframe.m1, t - BEFORE, t + AFTER)
            except Exception as e:  # noqa: BLE001  one symbol does not stop the file
                log.warning("neurograph portafoglio, bars of %s: %s", symbol, type(e).__name__)
                continue
            bars.update({b.ts: b for b in got if t - BEFORE <= b.ts <= t + AFTER})
        if bars:
            rows.append({"riga": "prezzi", "schema": SCHEMA, "esecuzione": str(fid), "simbolo": symbol,
                         "inviato": _ts(sent), "eseguito": _ts(filled),
                         "barre": [{"t": _ts(t), "o": _num(b.open), "h": _num(b.high), "l": _num(b.low), "c": _num(b.close),
                                    "v": _num(b.volume)} for t, b in sorted(bars.items())]})
    return rows


async def build_rows(session: AsyncSession, day: date, now: datetime) -> list[dict]:
    start, end = day_bounds(day)
    mine = await _portfolios(session)
    ids = [p.id for p, _ in mine]
    snaps = {s.portfolio_id: s for s in await session.scalars(
        select(EquitySnapshot).ext(distinct_on(EquitySnapshot.portfolio_id))
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts >= start, EquitySnapshot.ts < end)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts.desc(), EquitySnapshot.id.desc()))}
    flows = await _flows(session, ids, start, end)
    rows: list[dict] = []
    for p, head in mine:
        s = snaps.get(p.id)
        if s is not None:
            rows.append({"riga": "valore", **head, "giorno": day.isoformat(), "ts": _ts(s.ts),
                         "valore_eur": _num(s.equity_eur), "liquidita_eur": _num(s.cash_eur),
                         "esposizione_eur": _num(s.exposure_eur), "versamenti": flows.get(p.id, {})})
    for c in await session.scalars(
            select(AgentCostDay).where(AgentCostDay.day > day - timedelta(days=COST_DAYS), AgentCostDay.day <= day)
            .order_by(AgentCostDay.day, AgentCostDay.paperclip_agent_id)):
        rows.append({"riga": "costo", "schema": SCHEMA, "giorno": c.day.isoformat(), "agente_id": c.paperclip_agent_id,
                     "agente": c.paperclip_agent_name, "api_usd": _num(c.api_usd),
                     "abbonamento_usd": _num(c.subscription_usd), "altro_usd": _num(c.other_usd), "corse": c.runs})
    if day == now.astimezone(ROME).date() - timedelta(days=1):
        heads = {p.id: head for p, head in mine}
        for pos, ins in (await session.execute(
                select(Position, Instrument).join(Instrument, Instrument.symbol == Position.symbol)
                .where(Position.portfolio_id.in_(ids), holds_a_lot())
                .order_by(Position.portfolio_id, Position.symbol))).all():
            rows.append({"riga": "posizione", **heads[pos.portfolio_id], "rilevata": _ts(now), "simbolo": pos.symbol,
                         "classe": _val(ins.asset_class), "settore": ins.sector, "valuta": ins.currency,
                         "quantita": _num(pos.qty), "prezzo_medio": _num(pos.avg_price), "aperta": _ts(pos.opened_at)})
    return rows


def pending(today: date, done: set[str]) -> list[date]:
    """The days not yet sent before `today`, the newest first."""
    n = (today - FIRST_DAY).days
    days = (today - timedelta(days=i) for i in range(1, n + 1))
    return [d for d in days if d.isoformat() not in done][:DAYS_PER_PASS]


async def run_portafoglio(now: datetime, *, sessionmaker: async_sessionmaker[AsyncSession],
                          http: httpx.AsyncClient, router, settings=None) -> dict | None:
    """One pass: None outside the window or without a key, else what was sent."""
    settings = settings or get_settings()
    key = _key(settings)
    local = now.astimezone(ROME)
    if key is None or not SEND_AT <= local.time() < SEND_UNTIL:
        return None
    url = (await risolvi(sessionmaker, settings=settings)).dati
    if not url:
        return None
    register_secret(key)
    async with sessionmaker() as session:
        done = set((await session.scalars(select(JobRun.key).where(JobRun.job == JOB))).all())
    out: dict = {"sent": [], "failed": []}
    for day in pending(local.date(), done):
        async with sessionmaker() as session:
            rows = await build_rows(session, day, now)
            fills = await _broker_fills(session, *day_bounds(day))
        rows += await price_rows(router, fills)
        body = body_of(rows)
        if len(body) > MAX_BODY:
            out["failed"].append({"day": day.isoformat(), "reason": "file over 64 MB"})
            continue
        r = await _post(http, url, key, KIND, day, VERSION, body, len(rows))
        await pulses.add(None, pulses.NG_SEND, KIND, ok=r.status == CONFIRMED)  # Database → Sestante
        if r.status != CONFIRMED:
            out["failed"].append({"day": day.isoformat(), "reason": f"{r.status} {r.http_status}: {r.message}"})
            log.warning("neurograph portafoglio %s: %s %s %s", day, r.status, r.http_status, r.message)
            break  # an older Sestante does not know this file, or is unreachable: the next pass tries again
        async with sessionmaker() as session:
            await run_job_once(session, JOB, day.isoformat())
            await session.commit()
        out["sent"].append({"day": day.isoformat(), "rows": len(rows)})
        log.info("neurograph portafoglio %s: %s rows sent", day, len(rows))
    return out


class NeurographPortfolioJob:
    def __init__(self, sessionmaker, http, router, *, clock=lambda: datetime.now(UTC), check_s: float = CHECK_S) -> None:
        self._sm, self._http, self._router, self._clock, self._check_s = sessionmaker, http, router, clock, check_s

    async def tick(self) -> dict | None:
        try:
            return await run_portafoglio(self._clock(), sessionmaker=self._sm, http=self._http, router=self._router)
        except Exception:
            log.exception("neurograph portafoglio failed")
            return None

    async def run(self) -> None:
        import asyncio

        from smtrading.worker.jobstate import job_tick
        while True:
            await self.tick()
            await job_tick()
            await asyncio.sleep(self._check_s)
