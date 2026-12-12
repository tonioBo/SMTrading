"""The Laboratorio's trials (owner 12/12, spec 2026-12-12-lab-portafogli-per-strategia): every lab strategy
«sperimentale» (within the 5 places) has its own hidden portfolio «Laboratorio · LAB-n», 4.000 EUR, base EUR, profile
Moderato, outside the totals and the goals, not exported to Sestante, no broker, no agent. SMTrading alone runs it on
the strategy's nightly signals with the backtester's rules (`lab.prove_job`); the agents never trade it (`lab.rules`).

- opened when the strategy is sperimentale and has no open trial for that sperimentale period (`stato_dal`: when it
  last entered «sperimentale»; a trial ended in that same period is not reopened);
- ended when the strategy is no longer an active sperimentale (new, new_reale, ritirata, respinta: `motivo` = the
  status) or its criteria are stale (`motivo` «stallo»); its positions are then closed at the next open and the
  portfolio archived once flat (`lab.prove_job`).

The portfolio copies the old shared Laboratorio's slippage, timezone and fee rules when it exists (else the Ricerca
notturna's defaults). The caller commits."""

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.lab.lifecycle import EXPERIMENTAL, LabState
from smtrading.lab.models import LabProva
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import RiskProfile
from smtrading.twins.core import MAX_NAME
from smtrading.twins.setup import copy_fee_rules, free_name

log = logging.getLogger("smtrading.lab")

NOME_PREFISSO = "Laboratorio · "
CAPITALE = Decimal(4000)
AUTORE = "laboratorio"
EUR = "EUR"
SLIPPAGE_BPS = 5
STALLO = "stallo"


async def prova_aperta(session: AsyncSession, ref: str) -> LabProva | None:
    return await session.scalar(select(LabProva).where(LabProva.ref == ref, LabProva.finita_at.is_(None)))


async def ultima_prova(session: AsyncSession, ref: str) -> LabProva | None:
    """The open trial of `ref`, else its newest ended one."""
    return await session.scalar(select(LabProva).where(LabProva.ref == ref)
                                .order_by(LabProva.finita_at.is_(None).desc(), LabProva.iniziata_at.desc(),
                                          LabProva.id.desc()).limit(1))


async def portafogli_prova(session: AsyncSession) -> set[uuid.UUID]:
    """Every trial portfolio, archived ones included."""
    return set(await session.scalars(select(LabProva.portfolio_id)))


async def _portafoglio(session: AsyncSession, ref: str) -> Portfolio:
    from smtrading.lab.runner import lab_portfolio
    shared = await lab_portfolio(session)
    profile = await session.scalar(select(RiskProfile.id).where(RiskProfile.name.ilike("%Moderato%"))
                                   .order_by(RiskProfile.name).limit(1))
    p = await create_portfolio(
        session, name=await free_name(session, (NOME_PREFISSO + ref)[:MAX_NAME]), initial_cash=CAPITALE,
        base_currency=EUR, slippage_bps=shared.slippage_bps if shared is not None else SLIPPAGE_BPS,
        timezone=shared.timezone if shared is not None else "Europe/Rome", author_id=AUTORE,
        risk_profile_id=profile)
    p.in_totals = False
    p.neurograph_export = False
    if shared is not None:
        await copy_fee_rules(session, shared, p)
    await session.flush()
    return p


async def dichiarazione(session: AsyncSession, ref: str):
    """The strategy's parsed declaration (`lab.declaration.Declaration`), None when missing or invalid."""
    from smtrading.lab.declaration import parse_declaration
    from smtrading.lab.models import LabStrategy
    raw = await session.scalar(select(LabStrategy.declaration).where(LabStrategy.ref == ref))
    if raw is None:
        log.warning("laboratorio %s: no code stored, no trial", ref)
        return None
    try:
        return parse_declaration(raw)
    except Exception:
        log.exception("laboratorio %s: invalid declaration", ref)
        return None


def _in_prova(st: LabState) -> bool:
    return st.status == EXPERIMENTAL and not st.over_cap


async def apri_e_chiudi(session: AsyncSession, now: datetime, states: dict[str, LabState],
                        criteria: dict) -> list[str]:
    """Open and end the trials from the lifecycle (`states`) and the criteria (`criteria[ref].stale`); one Italian
    line per change."""
    out: list[str] = []
    for t in list(await session.scalars(select(LabProva).where(LabProva.finita_at.is_(None))
                                        .order_by(LabProva.id))):
        st = states.get(t.ref)
        crit = criteria.get(t.ref)
        if st is None or not _in_prova(st):
            why = "oltre i posti" if st is not None and st.status == EXPERIMENTAL else (
                st.status if st is not None else "stato sconosciuto")
        elif crit is not None and crit.stale:
            why = STALLO
        else:
            continue
        t.finita_at, t.motivo = now, why
        out.append(f"{t.ref}: prova finita ({why})")
    await session.flush()
    for ref, st in sorted(states.items(), key=lambda kv: kv[0]):
        if not _in_prova(st):
            continue
        dal = st.entered(EXPERIMENTAL) or st.since
        last = await ultima_prova(session, ref)
        if last is not None and (last.finita_at is None or last.stato_dal >= dal):
            continue  # open, or ended in this same sperimentale period (stale): not reopened
        if await dichiarazione(session, ref) is None:
            continue  # nothing to run: no portfolio (logged by `dichiarazione`)
        p = await _portafoglio(session, ref)
        session.add(LabProva(ref=ref, portfolio_id=p.id, stato_dal=dal, iniziata_at=now))
        out.append(f"{ref}: prova aperta in «{p.name}»")
    await session.flush()
    return out


SIGNAL_WAIT = timedelta(hours=12)
JOB_SEGNALI = "lab.segnali"  # job_runs: per (trial portfolio, market, day) the newest signal time consumed


@dataclass(frozen=True)
class Segnali:
    signals: dict[str, str]  # symbol -> buy | sell (a symbol without one holds)
    watermark: datetime  # the newest `computed_at` read (else the previous one): stored with the evaluation


async def segnali(session: AsyncSession, ref: str, portfolio_id: uuid.UUID, market: str, day: date,
                  closed_at: datetime, now: datetime, *, since: datetime) -> Segnali | None:
    """The nightly signals a trial acts on when its market `market` of `day` is evaluated, or None to wait: the
    night of `day` not written yet and less than SIGNAL_WAIT since the close. The signals are the rows with a bar
    day up to `day` stored after the newest one consumed by the previous evaluations of that portfolio and market
    (JOB_SEGNALI, written in the evaluation's own transaction; else after `since`, the trial's start): a bar the
    night could only read late is acted on at the next evaluation, never lost nor used twice (the nightly moves a
    row's time only when its signal changes); the newest non-hold of each symbol wins."""
    from smtrading.lab.models import LabNight, LabSignal
    from smtrading.risk.models import JobRun
    from smtrading.twins.core import run_key
    if await session.get(LabNight, (ref, day)) is None and now < closed_at + SIGNAL_WAIT:
        return None
    prev = since
    for key, ran_at in (await session.execute(select(JobRun.key, JobRun.ran_at).where(
            JobRun.job == JOB_SEGNALI, JobRun.key.like(f"{portfolio_id}:{market}:%")))).all():
        if key < run_key(portfolio_id, market, day) and ran_at > prev:
            prev = ran_at
    out: dict[str, str] = {}
    mark = prev
    for row in await session.scalars(select(LabSignal).where(
            LabSignal.ref == ref, LabSignal.day <= day, LabSignal.computed_at > prev)
            .order_by(LabSignal.day, LabSignal.computed_at)):
        mark = max(mark, row.computed_at)
        if row.signal in ("buy", "sell"):
            out[row.symbol] = row.signal
    return Segnali(out, mark)


async def segna_consumati(session: AsyncSession, portfolio_id: uuid.UUID, market: str, day: date,
                          watermark: datetime) -> None:
    """Store what an evaluation consumed (in its own transaction, `segnali`)."""
    from sqlalchemy.dialects.postgresql import insert

    from smtrading.risk.models import JobRun
    from smtrading.twins.core import run_key
    await session.execute(insert(JobRun).values(job=JOB_SEGNALI, key=run_key(portfolio_id, market, day),
                                                ran_at=watermark).on_conflict_do_nothing())


async def proteggi(session: AsyncSession, qs, portfolio: Portfolio, ref: str, stop_pct: Decimal | None,
                   now: datetime) -> list[str]:
    """The declared stop of the strategy as a resting stop sell (GTC) under each held position's average price
    (avg × (1 − stop_pct/100), down to the tick), reduce-only, placed once per position (none while an exit
    waits; a new one if it was canceled and the position is still held); the symbols protected now."""
    from smtrading.common.errors import SMTError
    from smtrading.engine.models import OPEN_STATUSES, Order, OrderSide, OrderType
    from smtrading.engine.service import PlaceOrderRequest, place_order
    from smtrading.instruments.market_hours import local_date
    from smtrading.instruments.models import Instrument
    from smtrading.positions.models import Position
    from smtrading.twins.core import COID_PREFIX, SOURCE, coid
    if not stop_pct:
        return []
    out = []
    for pos in list(await session.scalars(select(Position).where(
            Position.portfolio_id == portfolio.id, Position.qty > 0).order_by(Position.symbol))):
        busy = await session.scalar(select(Order.id).where(
            Order.portfolio_id == portfolio.id, Order.symbol == pos.symbol, Order.side == OrderSide.sell,
            Order.status.in_(OPEN_STATUSES)).limit(1))
        instr = await session.get(Instrument, pos.symbol)
        if busy is not None or instr is None or not pos.avg_price:
            continue
        tick = instr.tick_size if instr.tick_size and instr.tick_size > 0 else Decimal("0.01")
        price = (pos.avg_price * (1 - stop_pct / 100) / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
        day = local_date(instr.market, now)
        today = await session.scalar(select(func.count()).select_from(Order).where(
            Order.portfolio_id == portfolio.id, Order.symbol == pos.symbol, Order.type == OrderType.stop,
            Order.client_order_id.like(f"{COID_PREFIX}:{day:%Y%m%d}:stop%"))) or 0
        key = coid(day, "stop" if not today else f"stop{today + 1}", pos.symbol, ref)  # one more after a cancel
        try:
            o = await place_order(session, qs, PlaceOrderRequest(
                portfolio_id=portfolio.id, symbol=pos.symbol, side=OrderSide.sell, type=OrderType.stop,
                qty=pos.qty, stop_price=price, client_order_id=key, source=SOURCE, reduce_only=True), now=now)
        except SMTError as e:
            log.warning("laboratorio %s: stop on %s not placed: %s", ref, pos.symbol, e.message)
            continue
        if o.status in OPEN_STATUSES:
            out.append(pos.symbol)
    return out


async def archivia(session: AsyncSession, now: datetime) -> list[str]:
    """Archive the portfolio of every ended trial once it holds nothing and has no open order."""
    from smtrading.admin.portfolio_ops import archive_portfolio
    from smtrading.common.errors import SMTError
    from smtrading.engine.models import OPEN_STATUSES, Order
    from smtrading.positions.models import Position
    out = []
    for t in list(await session.scalars(select(LabProva).where(
            LabProva.finita_at.is_not(None), LabProva.archiviata_at.is_(None)).order_by(LabProva.id))):
        busy = await session.scalar(select(Position.symbol).where(
            Position.portfolio_id == t.portfolio_id, Position.qty != 0).limit(1)) or await session.scalar(
            select(Order.id).where(Order.portfolio_id == t.portfolio_id, Order.status.in_(OPEN_STATUSES)).limit(1))
        if busy:
            continue
        try:
            await archive_portfolio(session, t.portfolio_id, by=AUTORE)
        except SMTError as e:
            log.warning("laboratorio %s: portfolio not archived: %s", t.ref, e.message)
            continue
        t.archiviata_at = now
        out.append(f"{t.ref}: portafoglio di prova archiviato")
    await session.flush()
    return out


__all__ = ["CAPITALE", "JOB_SEGNALI", "NOME_PREFISSO", "SIGNAL_WAIT", "STALLO", "Segnali", "apri_e_chiudi",
           "archivia", "dichiarazione", "portafogli_prova", "proteggi", "prova_aperta", "segna_consumati", "segnali",
           "ultima_prova"]
