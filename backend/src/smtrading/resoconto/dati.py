"""The data of a monthly report: what the portal already computes, put together. No maths of its own but the sums
written here: net of the agents' cost = the month's result − the cost in EUR at the current rate; best and worst = the
operations closed in the month by their net P/L.

- Real accounts (`real_money_portfolio_ids`): `reports.period.period_report` of the month, the numbers of
  `GET /api/reports/period?from=…&to=…` (result and return net of deposits and withdrawals, benchmarks, operations,
  the agents' costs).
- Simulated portfolios (live, not real, not a twin): `portfolio_section`, apart, never summed with the real ones.
- Open positions: `positions.open_view.open_positions` when the report is prepared (the page «Posizioni»).
- What went wrong: `resoconto.guasti`, real accounts only."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import SMTError
from smtrading.common.money import quantize_money
from smtrading.goals.benchmark import local_midnight
from smtrading.portfolios.models import Portfolio, live_portfolio_ids, real_money_portfolio_ids
from smtrading.positions.open_view import open_positions
from smtrading.reports.period import period_report, portfolio_section
from smtrading.resoconto.guasti import guasti

MESI = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre",
        "novembre", "dicembre")
SCORSO, CORRENTE = "scorso", "corrente"
QUANTE = 5  # best and worst operations shown


@dataclass(frozen=True)
class Mese:
    inizio: date
    fine: date  # the last day covered: the month's last, or today while it runs
    parziale: bool

    @property
    def chiave(self) -> str:
        return f"{self.inizio:%Y-%m}"

    @property
    def nome(self) -> str:
        return nome_mese(self.inizio)


def nome_mese(d: date) -> str:
    return f"{MESI[d.month - 1]} {d.year}"


def mese(quale: str, oggi: date) -> Mese:
    """The month just closed (`scorso`) or the running one (`corrente`, partial: up to today)."""
    if quale == CORRENTE:
        return Mese(oggi.replace(day=1), oggi, True)
    if quale != SCORSO:
        raise ValueError(f"mese sconosciuto: {quale}")
    fine = oggi.replace(day=1) - timedelta(days=1)
    return Mese(fine.replace(day=1), fine, False)


def migliori_peggiori(trades: list[dict[str, Any]], start: datetime, end: datetime,
                      quante: int = QUANTE) -> dict[str, Any]:
    """The operations closed in [start, end): how many, how many in gain, the best (net > 0) and the worst (net < 0);
    `senza_valore` those whose net result is unknown (a missing rate)."""
    closed = [t for t in trades if t["closed_at"] is not None and start <= t["closed_at"] < end]
    known = sorted((t for t in closed if t["net_pnl_eur"] is not None),
                   key=lambda t: (-t["net_pnl_eur"], t["symbol"], t["closed_at"]))
    wins = [t for t in known if t["net_pnl_eur"] > 0]
    losses = [t for t in known if t["net_pnl_eur"] < 0]
    return {"chiuse": len(closed), "in_guadagno": len(wins), "in_perdita": len(losses),
            "senza_valore": len(closed) - len(known),
            "migliori": wins[:quante], "peggiori": losses[::-1][:quante]}


def costi(agent_costs: dict[str, Any], risultato: Decimal | None, cambio: Decimal | None) -> dict[str, Any]:
    """The agents' cost in EUR at `cambio` (USD→EUR, None: unknown) and the month's result less it: `netto_eur` with
    the whole value of their work, `netto_fatturato_eur` with the part billed only (what is in the subscription left
    out). None when a term is unknown."""
    def eur(usd: Decimal) -> Decimal | None:
        return None if cambio is None else quantize_money(usd * cambio, "EUR")

    tutto, fatturato = eur(agent_costs["cost_usd"]), eur(agent_costs["billed_usd"])
    return {**agent_costs, "cambio": cambio, "cost_eur": tutto, "billed_eur": fatturato,
            "netto_eur": None if None in (risultato, tutto) else risultato - tutto,
            "netto_fatturato_eur": None if None in (risultato, fatturato) else risultato - fatturato}


async def _cambio(qs: Any) -> Decimal | None:
    try:
        return Decimal(await qs.get_fx_rate("USD", "EUR"))
    except SMTError:
        return None


async def _ids(session: AsyncSession) -> tuple[list, list]:
    real = real_money_portfolio_ids()
    reali = list(await session.scalars(select(Portfolio.id).where(Portfolio.id.in_(real)).order_by(Portfolio.name)))
    simulati = list(await session.scalars(
        select(Portfolio.id).where(Portfolio.id.in_(live_portfolio_ids()), Portfolio.id.not_in(real),
                                   Portfolio.twin_of_id.is_(None)).order_by(Portfolio.name)))
    return reali, simulati


async def raccogli(session: AsyncSession, qs: Any, m: Mese, now: datetime, zone: ZoneInfo, *,
                   redis: Any = None) -> dict[str, Any]:
    reali, simulati = await _ids(session)
    r = await period_report(session, qs, start=m.inizio, end=m.fine, portfolio_ids=reali, now=now, zone=zone,
                            max_trades=None)
    start = local_midnight(m.inizio, zone)
    end = min(local_midnight(m.fine + timedelta(days=1), zone), now)
    sim = (await portfolio_section(session, qs, start=m.inizio, end=m.fine, portfolio_ids=simulati, now=now, zone=zone)
           if simulati else None)
    return {
        "title": f"Resoconto di {m.nome}", "mese": m, "from": m.inizio, "to": m.fine, "generated_at": now,
        "timezone": str(zone),
        "portfolios": r["portfolios"], "total": r["total"], "benchmarks": r["benchmarks"],
        "operations": r["operations"],
        "chiuse": migliori_peggiori(r["operations"]["trades"], start, end),
        "costi": costi(r["agent_costs"], r["total"]["change_eur"], await _cambio(qs)),
        "posizioni": (await open_positions(session, qs, now, redis=redis))["positions"],
        "guasti": await guasti(session, reali, {p["portfolio_id"]: p["name"] for p in r["portfolios"]}, start, end),
        "simulati": sim,
    }
