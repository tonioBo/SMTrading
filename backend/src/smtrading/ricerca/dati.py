"""What the night reads (DB only: the `ricerca` container has no market-data provider): the baskets of the active
portfolios, the stored daily bars (`bars_1d`), the fee schedule per symbol in the instrument's currency and the lots.

- Baskets (`panieri`): one per portfolio of the active campaigns (`twins.setup.campaign_originals`): the symbols it
  holds and those of its approved strategies, each with at least MIN_BARRE stored daily bars in the last
  ANNI_STORIA years; crypto only when the portfolio holds crypto; at most MAX_SIMBOLI_PANIERE (the longest histories
  first). The basket's currency is the portfolio's.
- Fees (`carica`): the rule the backtests use (the portfolio's, else the global one; none → zero fees and a
  warning), converted into the instrument's currency at the last stored close of the pair `<rule><instrument>` (or
  the inverse of `<instrument><rule>`); without one the rule stays as it is, with a warning (the runner's fallback).
- Slippage: the portfolio's, else SLIPPAGE_BPS."""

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
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.ricerca import soglie
from smtrading.ricerca.spazio import Paniere
from smtrading.ricerca.valuta import Dati
from smtrading.signals.service import approved_strategies
from smtrading.storico.models import Bar1d
from smtrading.twins.setup import campaign_originals


def dal(oggi: date) -> date:
    return oggi - timedelta(days=365 * soglie.ANNI_STORIA)


async def _counts(session: AsyncSession, simboli: set[str], oggi: date) -> dict[str, int]:
    if not simboli:
        return {}
    rows = await session.execute(
        select(Bar1d.symbol, func.count()).where(Bar1d.symbol.in_(simboli), Bar1d.day >= dal(oggi),
                                                 Bar1d.day <= oggi).group_by(Bar1d.symbol))
    return {s: n for s, n in rows.all()}


async def panieri(session: AsyncSession, oggi: date | None = None) -> list[Paniere]:
    oggi = oggi or datetime.now(soglie.ROMA).date()
    pairs = await campaign_originals(session)
    if not pairs:
        return []
    approved = await approved_strategies(session)
    by_portfolio: dict[uuid.UUID, set[str]] = defaultdict(set)
    for a in approved:
        for p in a.portfolios:
            by_portfolio[p.id].update(a.symbols)
    out = []
    for _, p in pairs:
        held = set(await session.scalars(select(Position.symbol).where(Position.portfolio_id == p.id,
                                                                         Position.qty > 0)))
        wanted = held | by_portfolio.get(p.id, set())
        if not wanted:
            continue
        classes = dict((await session.execute(
            select(Instrument.symbol, Instrument.asset_class).where(Instrument.symbol.in_(wanted)))).all())
        crypto_held = any(classes.get(s) == AssetClass.crypto for s in held)
        wanted = {s for s in wanted if s in classes and (crypto_held or classes[s] != AssetClass.crypto)}
        counts = await _counts(session, wanted, oggi)
        ok = sorted((s for s in wanted if counts.get(s, 0) >= soglie.MIN_BARRE),
                    key=lambda s: (-counts[s], s))[:soglie.MAX_SIMBOLI_PANIERE]
        if ok:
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
