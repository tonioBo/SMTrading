"""The judgement of the candidates on their hidden test portfolios (the Laboratorio's criteria, `lab.criteria`).

Per candidate `in_prova` or `proposta` (its trades: the portfolio's round trips by FIFO lots from its fills, net of
fees, in EUR at today's rate; the open positions at today's mark; the hold-out mean per trade: the backtest's mean
of the candidate's out-of-sample trades):

- the hidden portfolio archived (by hand) → `ritirata` «portafoglio archiviato»;
- `in_prova`, at least 20 trading days and every criterion met → `proposta` and one notification to the CEO
  (`ricerca.proposta`, read by get_triggered_alerts; always proposed as a new RIC-n going through the same two
  periods as any new strategy, owner decision 12/12);
- `in_prova`, at least 20 trading days, net ≤ 0 and the drawdown criterion failed → `ritirata` «non funziona» (the
  family's verdict too);
- `in_prova` stale (60 trading days without meeting them) → `ritirata`: «non funziona» only on a negative result
  with enough trades, else «non provata abbastanza» (the family's verdict unchanged: it may come back);
- `proposta` unanswered for SCADENZA_PROPOSTA_GIORNI → `ritirata` «proposta senza risposta del CEO»;
- `proposta`: the CEO's approval of the ref (approvata / modificata) → `approvata_at`; a later respinta or revocata →
  `ritirata`; an approval of the parent adopting it (`regole.adottata`) → `approvata_at`, the second period starts
  and the parent stays off the real accounts until the owner's yes (`regole`); approved and 20 more trading days
  with the criteria still met → ready for the real accounts: the owner is asked, once, on Telegram
  (`consensi.service.chiedi`). Nothing here admits a strategy to the real accounts: only his yes in the portal does
  (owner decision 12/12 23:20).

The caller commits."""

import logging
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.agents.models import Agent
from smtrading.common.errors import SMTError
from smtrading.consensi import service as consensi
from smtrading.engine.quotesource import QuoteSource
from smtrading.events import notify
from smtrading.lab.criteria import MIN_TRADES, Criteria, TradeResult, measure
from smtrading.mcp.dto import to_jsonable
from smtrading.mcp.roles import role_of
from smtrading.performance.strategies import _PREC, _fills, _Rates, fifo_trades
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.ricerca import regole, soglie
from smtrading.ricerca.models import (
    IN_PROVA,
    NON_FUNZIONA,
    PROPOSTA,
    RITIRATA,
    RicercaCandidata,
    RicercaFamiglia,
)
from smtrading.risk.profiles import effective_risk_profile
from smtrading.signals.service import APPROVALS, strategy_states
from smtrading.valuation.service import value_portfolio

log = logging.getLogger("smtrading.ricerca")

KIND = "ricerca.proposta"
NON_FUNZIONA_TXT = "non funziona"
NON_PROVATA = "non provata abbastanza"
ARCHIVIATO = "portafoglio archiviato"


async def operazioni(session: AsyncSession, qs: QuoteSource, portafoglio_id) -> list[TradeResult]:
    fills, _, _ = await _fills(session, [portafoglio_id], portfolio_id=portafoglio_id)
    trades = fifo_trades(fills)
    marks: dict[str, Decimal] = {}
    if any(t.open_qty for t in trades):
        try:
            marks = {p.symbol: p.mark for p in (await value_portfolio(session, qs, portafoglio_id)).positions}
        except SMTError as e:
            log.warning("ricerca: portfolio %s not valued (%s)", portafoglio_id, e.code)
    rates = _Rates(qs)
    out = []
    for t in trades:
        with localcontext() as ctx:
            ctx.prec = _PREC
            costs = [await rates.eur(a, c) for c, a in sorted(t.costs.items())]
            cost = None if None in costs else sum(costs, Decimal(0))
            if t.open_qty == 0:
                real = await rates.eur(t.realized, t.currency)
                net = None if real is None or cost is None else real - cost
                out.append(TradeResult(t.closed_at, net, None))
            else:
                mark = marks.get(t.symbol)
                unreal = await rates.eur(t.unrealized(mark) + t.realized, t.currency) if mark is not None else None
                out.append(TradeResult(None, None, None if unreal is None or cost is None else unreal - cost))
    return out


def _dec(v) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except InvalidOperation:
        return None


def _criteri(c: Criteria) -> dict:
    return to_jsonable(asdict(c))


async def _ceo_id(session: AsyncSession) -> str | None:
    for a in await session.scalars(select(Agent).where(Agent.active.is_(True)).order_by(Agent.created_at)):
        if role_of(a.name) == "ceo":
            return str(a.id)
    return None


def _euro(v: Decimal) -> str:
    s = f"{v:+,.0f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €"


def testo_proposta(c: RicercaCandidata, crit: Criteria) -> str:
    head = (f"{c.ref} «{c.nome}»: {crit.trading_days} giorni di prova superati "
            f"({crit.closed_trades} operazioni, netto {_euro(crit.net_pnl_eur)}).")
    if c.genitore_ref:
        return (f"{head} Messa a punto di {c.genitore_ref} ({c.descrizione}), proposta come strategia nuova {c.ref}: "
                f"segue gli stessi due periodi di una strategia nuova, sui conti reali solo dopo il secondo periodo e "
                f"col sì di Matteo nel portale.")
    return (f"{head} Proposta come strategia nuova {c.ref}: {c.descrizione}. Segue gli stessi due periodi di ogni "
            f"strategia nuova: sui conti reali solo dopo il secondo periodo e col sì di Matteo nel portale.")


def testo_reale(c: RicercaCandidata, crit: Criteria) -> str:
    perche = (f"Ha superato anche il secondo periodo di prova: {crit.trading_days} giorni di borsa, "
              f"{crit.closed_trades} operazioni chiuse, guadagno netto {_euro(crit.net_pnl_eur)}.")
    if c.genitore_ref:
        perche += f" È una messa a punto di {c.genitore_ref}."
    return consensi.testo_richiesta(c.ref, c.nome, perche)


def media_scalata(media: Decimal | None, n_simboli: int, max_pct: Decimal | None,
                  max_eur: Decimal | None) -> Decimal | None:
    """The backtest's mean per trade at the live position size: the backtest gives each symbol CAPITALE / n; the
    hidden portfolio also caps a position at the risk profile's max_position_pct and max_order_notional_eur."""
    if media is None:
        return None
    slot = Decimal(soglie.CAPITALE) / max(n_simboli, 1)
    live = slot
    if max_pct:
        live = min(live, Decimal(soglie.CAPITALE) * max_pct / 100)
    if max_eur:
        live = min(live, max_eur)
    return media * live / slot


async def _famiglia_non_funziona(session: AsyncSession, c: RicercaCandidata, now: datetime, why: str) -> None:
    fam = await session.get(RicercaFamiglia, c.famiglia)
    if fam is not None:
        fam.verdetto, fam.verdetto_at, fam.motivo = NON_FUNZIONA, now, f"{c.ref}: {why}"


def _ritira(c: RicercaCandidata, now: datetime, why: str) -> None:
    c.stato, c.motivo, c.chiusa_at, c.aggiornata_at = RITIRATA, why, now, now


async def giudica(session: AsyncSession, qs: QuoteSource, today: date, now: datetime) -> list[str]:
    """Judge every candidate in test; one Italian line per change."""
    out: list[str] = []
    rows = list(await session.scalars(select(RicercaCandidata).where(
        RicercaCandidata.stato.in_((IN_PROVA, PROPOSTA))).order_by(RicercaCandidata.id)))
    if not rows:
        return out
    states = await strategy_states(session)
    for c in rows:
        p = await session.get(Portfolio, c.portafoglio_id) if c.portafoglio_id else None
        if p is None or p.status == PortfolioStatus.archived:
            _ritira(c, now, ARCHIVIATO)
            out.append(f"{c.ref}: ritirata ({ARCHIVIATO})")
            continue
        trades = await operazioni(session, qs, p.id)
        since = (c.in_prova_dal or now).astimezone(soglie.ROMA).date()
        approved = c.approvata_at.astimezone(soglie.ROMA).date() if c.approvata_at else None
        profile = await effective_risk_profile(session, p)
        hold = media_scalata(_dec((c.metriche or {}).get("media_operazione")), len(c.simboli or []),
                             profile.max_position_pct if profile is not None else None,
                             profile.max_order_notional_eur if profile is not None else None)
        crit = measure(trades, since=since, today=today, holdout_mean=hold, new_since=approved)
        c.criteri, c.aggiornata_at = _criteri(crit), now
        if c.stato == IN_PROVA:
            if crit.met["giorni"] and crit.all_met:
                c.stato, c.proposta_at = PROPOSTA, now
                testo = testo_proposta(c, crit)
                await notify(session, portfolio_id=None, kind=KIND, agent_id=await _ceo_id(session),
                             payload={"ref": c.ref, "nome": c.nome, "testo": testo})
                out.append(f"{c.ref}: proposta al CEO")
            elif crit.met["giorni"] and crit.net_pnl_eur <= 0 and not crit.met["drawdown"]:
                why = f"{NON_FUNZIONA_TXT}: perdita {_euro(crit.net_pnl_eur)}, drawdown {crit.max_drawdown_pct}%"
                _ritira(c, now, why)
                await _famiglia_non_funziona(session, c, now, why)
                out.append(f"{c.ref}: ritirata ({NON_FUNZIONA_TXT})")
            elif crit.stale:
                if crit.closed_trades >= MIN_TRADES and crit.net_pnl_eur <= 0:
                    why = f"{NON_FUNZIONA_TXT}: {soglie.GIORNI_STALLO} giorni senza risultato positivo"
                    _ritira(c, now, why)
                    await _famiglia_non_funziona(session, c, now, why)
                else:
                    _ritira(c, now, NON_PROVATA)
                out.append(f"{c.ref}: ritirata ({c.motivo})")
            continue
        if (c.approvata_at is None and c.proposta_at is not None
                and now - c.proposta_at > timedelta(days=soglie.SCADENZA_PROPOSTA_GIORNI)):
            _ritira(c, now, "proposta senza risposta del CEO")
            out.append(f"{c.ref}: ritirata (proposta senza risposta del CEO)")
            continue
        st = states.get(c.ref)
        if st is not None and st.status not in APPROVALS and c.approvata_at is not None:
            _ritira(c, now, f"{st.status} dal CEO")
            out.append(f"{c.ref}: ritirata ({st.status} dal CEO)")
            continue
        if st is not None and st.status == "respinta":
            _ritira(c, now, "respinta dal CEO")
            out.append(f"{c.ref}: ritirata (respinta dal CEO)")
            continue
        if c.approvata_at is None and st is not None and st.status in APPROVALS:
            c.approvata_at = now
            out.append(f"{c.ref}: approvata dal CEO")
            continue
        if c.approvata_at is None and c.genitore_ref:
            found = await regole.adottata(session, c.genitore_ref)
            if found is not None and found.id == c.id:
                # owner 12/12: the same second period as a RIC-n approved as new (the real-account gate waits)
                c.approvata_at = now
                c.motivo = f"adottata come modificata di {c.genitore_ref}: secondo periodo in corso"
                out.append(f"{c.ref}: adottata come modificata di {c.genitore_ref}")
                continue
        if c.approvata_at is not None and crit.reale_ready:
            why = await regole.non_approvata(session, c)
            if why is not None:
                c.motivo = f"secondo periodo superato, ma {why}"
            elif await consensi.chiedi(session, c.ref, c.approvata_at, now, testo_reale(c, crit)):
                out.append(f"{c.ref}: secondo periodo superato, aspetta il sì di Matteo per i conti reali")
    await session.flush()
    return out
