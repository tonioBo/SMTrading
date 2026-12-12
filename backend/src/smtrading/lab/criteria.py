"""The promotion criteria of a lab strategy, measured by SMTrading on its real trades (all
of them must hold for the CEO to promote it to «new»):

- at least 20 trading days since it became sperimentale;
- at least 10 closed trades;
- net P/L after costs above zero;
- drawdown at most 10 % of its 4.000 share, from the peak of its cumulative P/L (closed
  trades in order of closing, then the open positions at today's mark);
- mean net P/L per trade at least half the mean of its final run (hold-out), judged only
  with 10 trades or more.

Stale: 60 trading days without meeting them. Ready for «new_reale» (`reale_ready`): 20 more trading days after «new»
without a failed night, criteria still met; the CEO then asks with «new_reale» and the owner's yes in the portal opens
the real accounts (`consensi.service`). Trading days are Monday to Friday."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from smtrading.goals.periods import business_days

SHARE_EUR = Decimal(4000)
MIN_DAYS = 20
MIN_TRADES = 10
MAX_DRAWDOWN_PCT = Decimal(10)
MIN_LIVE_VS_HOLDOUT = Decimal("0.5")
STALE_DAYS = 60
REAL_DAYS = 20


@dataclass(frozen=True)
class TradeResult:
    closed_at: datetime | None
    net_eur: Decimal | None  # closed: realised minus costs
    unrealized_eur: Decimal | None  # open: at today's mark


@dataclass
class Criteria:
    trading_days: int
    closed_trades: int
    net_pnl_eur: Decimal
    max_drawdown_pct: Decimal
    live_mean_per_trade: Decimal | None
    holdout_mean_per_trade: Decimal | None
    live_vs_holdout: Decimal | None
    met: dict[str, bool] = field(default_factory=dict)
    all_met: bool = False
    stale: bool = False
    reale_ready: bool = False
    nights_without_signals: int = 0


def _after(d: date, today: date) -> int:
    return business_days(d + timedelta(days=1), today)


def measure(trades: list[TradeResult], *, since: date, today: date,
            holdout_mean: Decimal | None, new_since: date | None = None,
            errors_since_new: int = 0, nights_without_signals: int = 0) -> Criteria:
    closed = sorted((t for t in trades if t.closed_at is not None and t.net_eur is not None),
                    key=lambda t: t.closed_at)
    open_value = sum((t.unrealized_eur or Decimal(0) for t in trades if t.closed_at is None),
                     Decimal(0))
    cum = peak = worst = Decimal(0)
    for t in closed:
        cum += t.net_eur
        peak = max(peak, cum)
        worst = max(worst, peak - cum)
    end = cum + open_value
    worst = max(worst, peak - end)
    net = end
    dd_pct = (worst / SHARE_EUR * 100).quantize(Decimal("0.01"))
    n = len(closed)
    live_mean = (sum((t.net_eur for t in closed), Decimal(0)) / n) if n else None
    ratio = None
    if n >= MIN_TRADES and live_mean is not None and holdout_mean:
        ratio = (live_mean / holdout_mean).quantize(Decimal("0.01"))
    days = _after(since, today)
    met = {
        "giorni": days >= MIN_DAYS,
        "operazioni": n >= MIN_TRADES,
        "netto": net > 0,
        "drawdown": dd_pct <= MAX_DRAWDOWN_PCT,
        "vivo_vs_storico": ratio is not None and ratio >= MIN_LIVE_VS_HOLDOUT,
    }
    all_met = all(met.values())
    ready = (new_since is not None and _after(new_since, today) >= REAL_DAYS
             and errors_since_new == 0 and all_met)
    return Criteria(trading_days=days, closed_trades=n, net_pnl_eur=net,
                    max_drawdown_pct=dd_pct, live_mean_per_trade=live_mean,
                    holdout_mean_per_trade=holdout_mean, live_vs_holdout=ratio, met=met,
                    all_met=all_met, stale=days >= STALE_DAYS and not all_met,
                    reale_ready=ready, nights_without_signals=nights_without_signals)




async def lab_criteria(session, qs, states: dict, today: date, *, redis=None
                       ) -> dict[str, Criteria]:
    """The criteria of every lab strategy in ``states`` (lab.lifecycle), from its real trades,
    its final run and its nights. The trades (owner 12/12, `lab.prove`): a sperimentale with a
    trial, its trial portfolio's only, the clock from the trial's start; a new / new_reale that
    had a trial, that trial's trades plus the ones attributed to it on every other portfolio
    (performance.strategies), the clock from the trial's start; without a trial (decided before
    the trials), the attributed ones on every portfolio, the clock from «sperimentale»."""
    from sqlalchemy import select

    from smtrading.backtest.models import Backtest
    from smtrading.lab.lifecycle import EXPERIMENTAL, NEW
    from smtrading.lab.models import LabNight, LabStrategy
    from smtrading.lab.prove import ultima_prova
    from smtrading.performance.strategies import strategy_performance
    from smtrading.ricerca.giudizio import operazioni

    if not states:
        return {}
    rows = [r for r in await strategy_performance(session, qs, redis=redis) if r.ref in states]
    trades: dict[str, list[TradeResult]] = {}
    for r in rows:
        for v in r.trade_list:
            net = (None if v.realized_pnl_eur is None or v.costs_eur is None
                   else v.realized_pnl_eur - v.costs_eur)
            trades.setdefault(r.ref, []).append(TradeResult(
                v.closed_at if not v.open_qty else None, net, v.unrealized_pnl_eur))
    out: dict[str, Criteria] = {}
    for ref, st in states.items():
        ls = (await session.execute(select(LabStrategy).where(LabStrategy.ref == ref))
              ).scalar_one_or_none()
        hold = None
        if ls is not None and ls.holdout_backtest_id is not None:
            bt = await session.get(Backtest, ls.holdout_backtest_id)
            pnl = [Decimal(str(t["pnl"])) for t in ((bt.result or {}).get("trades") or [])
                   ] if bt is not None else []
            hold = sum(pnl, Decimal(0)) / len(pnl) if pnl else None
        nights = list(await session.scalars(
            select(LabNight).where(LabNight.ref == ref).order_by(LabNight.day.desc())))
        bad = 0
        for n in nights:
            if n.status == "ok":
                break
            bad += 1
        entered = st.entered(EXPERIMENTAL) or st.since
        mine = trades.get(ref, [])
        trial = await ultima_prova(session, ref)
        if trial is not None:
            own = await operazioni(session, qs, trial.portfolio_id)
            mine = own if st.status == EXPERIMENTAL else own + mine
            entered = trial.iniziata_at
        new_since = st.entered(NEW)
        errors = sum(1 for n in nights if new_since is not None and n.status != "ok"
                     and n.day >= new_since.date())
        out[ref] = measure(mine, since=entered.date(), today=today,
                           holdout_mean=hold,
                           new_since=new_since.date() if new_since else None,
                           errors_since_new=errors, nights_without_signals=bad)
    return out


__all__ = ["Criteria", "TradeResult", "lab_criteria", "measure"]
