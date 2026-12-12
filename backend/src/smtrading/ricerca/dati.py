"""What the night reads (DB only: the `ricerca` container has no market-data provider): the baskets of the active
portfolios, the stored daily bars (`bars_1d`), the fee schedule per symbol in the instrument's currency and the lots.

- Baskets (`panieri`): one per portfolio, whatever the campaigns (until 12/12/2026 the active campaigns' only: with the
  one campaign over, no basket at all): every live portfolio but the Laboratorio, the twins and the hidden test ones
  (`portfolios.models.hidden_portfolio_ids`: «Laboratorio · LAB-n», «Ricerca · …», «Opzioni prova»); a real one is
  only read, a risk halt (reduce_only, locked) does not matter. Its symbols: the ones it holds and those of its
  approved strategies, each with at least MIN_BARRE stored daily bars in the last ANNI_STORIA years; crypto only when
  the portfolio holds crypto; at most MAX_SIMBOLI_PANIERE (the held ones first, then the longest histories). Fewer
  than `soglie.min_simboli_paniere()` symbols: skipped, with the reason logged and returned in `saltati`.
- Currencies: the basket carries its portfolio's currency, but each symbol is traded in its own, on an equal share of
  CAPITALE units: the P/Ls add up as local returns, exchange-rate moves left out (as in every other backtest).
- `Paniere.portafoglio_id` → `Famiglia.portafoglio_id`: that portfolio's fees and slippage are the ones the family
  pays, and the ones copied on the hidden test portfolio of its candidates; nothing is written on the portfolio.
- Fees (`carica`): the rule the backtests use (the portfolio's, else the global one; none → zero fees and a
  warning), converted into the instrument's currency at the last stored close of the pair `<rule><instrument>` (or
  the inverse of `<instrument><rule>`); without one the rule stays as it is, with a warning (the runner's fallback).
- Slippage: the portfolio's, else SLIPPAGE_BPS."""

import logging
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.backtest.runner import rule_in_currency, zero_fee_rule
from smtrading.common.errors import SMTError
from smtrading.fees.calculator import FeeRuleData
from smtrading.fees.resolver import load_rules, resolve_rule
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata.types import Bar
from smtrading.portfolios.models import Portfolio, hidden_portfolio_ids, live_portfolio_ids
from smtrading.positions.models import Position
from smtrading.ricerca import soglie
from smtrading.ricerca.spazio import Paniere
from smtrading.ricerca.valuta import Dati
from smtrading.signals.service import approved_strategies
from smtrading.storico.models import Bar1d

log = logging.getLogger("smtrading.ricerca")


def dal(oggi: date) -> date:
    return oggi - timedelta(days=365 * soglie.ANNI_STORIA)


async def _counts(session: AsyncSession, simboli: set[str], oggi: date) -> dict[str, int]:
    if not simboli:
        return {}
    rows = await session.execute(
        select(Bar1d.symbol, func.count()).where(Bar1d.symbol.in_(simboli), Bar1d.day >= dal(oggi),
                                                 Bar1d.day <= oggi).group_by(Bar1d.symbol))
    return {s: n for s, n in rows.all()}


async def panieri(session: AsyncSession, oggi: date | None = None, saltati: list[str] | None = None
                  ) -> list[Paniere]:
    """The baskets; `saltati` gets one line in Italian per portfolio left without one."""
    oggi = oggi or datetime.now(soglie.ROMA).date()
    minimo = soglie.min_simboli_paniere()

    def skip(p: Portfolio, why: str) -> None:
        log.warning("ricerca: no basket for %s: %s", p.name, why)
        if saltati is not None:
            saltati.append(f"«{p.name}»: {why}")

    portfolios = list(await session.scalars(
        select(Portfolio).where(Portfolio.id.in_(live_portfolio_ids()), Portfolio.lab.is_(False),
                                Portfolio.twin_of_id.is_(None), Portfolio.id.not_in(hidden_portfolio_ids()))
        .order_by(Portfolio.created_at, Portfolio.name)))
    approved = await approved_strategies(session)
    by_portfolio: dict[uuid.UUID, set[str]] = defaultdict(set)
    for a in approved:
        for p in a.portfolios:
            by_portfolio[p.id].update(a.symbols)
    out = []
    for p in portfolios:
        held = set(await session.scalars(select(Position.symbol).where(Position.portfolio_id == p.id,
                                                                         Position.qty > 0)))
        wanted = held | by_portfolio.get(p.id, set())
        if not wanted:
            skip(p, "nessun simbolo (né posizioni né strategie approvate)")
            continue
        classes = dict((await session.execute(
            select(Instrument.symbol, Instrument.asset_class).where(Instrument.symbol.in_(wanted)))).all())
        crypto_held = any(classes.get(s) == AssetClass.crypto for s in held)
        wanted = {s for s in wanted if s in classes and (crypto_held or classes[s] != AssetClass.crypto)}
        counts = await _counts(session, wanted, oggi)
        ok = sorted((s for s in wanted if counts.get(s, 0) >= soglie.MIN_BARRE),
                    key=lambda s: (s not in held, -counts[s], s))[:soglie.MAX_SIMBOLI_PANIERE]
        if len(ok) < minimo:
            skip(p, f"{len(ok)} simboli con almeno {soglie.MIN_BARRE} giorni di prezzi, ne servono {minimo} (con "
                    f"meno, uno solo fa sempre più del {soglie.MAX_QUOTA_SIMBOLO * 100:.0f}% del risultato)")
            continue
        out.append(Paniere(chiave=f"p:{p.code or str(p.id)[:8]}", portafoglio_id=str(p.id), nome=p.name,
                           valuta=p.base_currency, simboli=tuple(sorted(ok))))
    return out


async def barre(session: AsyncSession, simboli: list[str], oggi: date) -> dict[str, list[Bar]]:
    out: dict[str, list[Bar]] = {s: [] for s in simboli}
    rows = await session.execute(
        select(Bar1d).where(Bar1d.symbol.in_(simboli), Bar1d.day >= dal(oggi), Bar1d.day <= oggi)
        .order_by(Bar1d.symbol, Bar1d.day))
    for (b,) in rows.all():
        out[b.symbol].append(Bar(b.ts, b.open, b.high, b.low, b.close, b.volume or Decimal(0)))
    return out


async def _fx(session: AsyncSession, base: str, quote: str) -> Decimal | None:
    for sym, invert in ((f"{base}{quote}", False), (f"{quote}{base}", True)):
        close = await session.scalar(select(Bar1d.close).where(Bar1d.symbol == sym)
                                     .order_by(Bar1d.day.desc()).limit(1))
        if close is not None and close > 0:
            return 1 / close if invert else close
    return None


async def carica(session: AsyncSession, simboli: list[str], portafoglio_id: str | None, oggi: date,
                 *, cache: dict[str, list[Bar]] | None = None) -> tuple[Dati, list[str]]:
    """The family's data: bars (from `cache` when given, filled as read), fee rules, lots, slippage."""
    warnings: list[str] = []
    pid = uuid.UUID(portafoglio_id) if portafoglio_id else None
    portfolio = await session.get(Portfolio, pid) if pid else None
    instruments = {i.symbol: i for i in await session.scalars(
        select(Instrument).where(Instrument.symbol.in_(simboli)))}
    missing = [s for s in simboli if cache is None or s not in cache]
    read = await barre(session, missing, oggi) if missing else {}
    if cache is not None:
        cache.update(read)
    bars = {s: (cache[s] if cache is not None and s in cache else read.get(s, [])) for s in simboli}
    rules = await load_rules(session)
    fees: dict[str, FeeRuleData] = {}
    for s in simboli:
        instr = instruments.get(s)
        if instr is None:
            warnings.append(f"strumento sconosciuto: {s}")
            bars.pop(s, None)
            continue
        try:
            rule = resolve_rule(rules, portfolio_id=pid or uuid.UUID(int=0), asset_class=instr.asset_class,
                                side="buy")
        except SMTError:
            warnings.append(f"nessuna commissione per {s}: calcolata senza")
            fees[s] = zero_fee_rule()
            continue
        if rule.currency != instr.currency:
            rate = await _fx(session, rule.currency, instr.currency)
            if rate is None:
                warnings.append(f"commissione di {s} non convertita {rule.currency}->{instr.currency}")
            else:
                rule = rule_in_currency(rule, instr.currency, rate)
        fees[s] = rule
    lots = {s: (i.lot_size if i.lot_size and i.lot_size > 0 else Decimal(1)) for s, i in instruments.items()}
    slip = portfolio.slippage_bps if portfolio is not None and portfolio.slippage_bps else soglie.SLIPPAGE_BPS
    return Dati(barre={s: b for s, b in bars.items() if s in fees}, commissioni=fees, lotti=lots,
                slippage_bps=slip), warnings


def utcnow() -> datetime:
    return datetime.now(UTC)
