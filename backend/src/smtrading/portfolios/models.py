import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Select,
    String,
    false,
    func,
    or_,
    select,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.brokers.live import LIVE_KINDS
from smtrading.brokers.models import BrokerLink
from smtrading.common.db import Base
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.ledger.models import NUM, str_enum


class PortfolioStatus(enum.StrEnum):
    active = "active"
    reduce_only = "reduce_only"
    locked = "locked"
    # hidden and frozen: no trading, no jobs; the ledger stays as it is (Task 13)
    archived = "archived"


ARCHIVED_MESSAGE = "Portafoglio archiviato"
# the short code the agents use for a portfolio (task titles, messages)
CODE_PATTERN = r"^[A-Z0-9]{2,6}$"
# minutes before the session close at which the safety net closes an intraday portfolio's
# positions (the column default; the backtests' session-close exit uses it too)
DEFAULT_DAY_CLOSE_MINUTES = 10


class Portfolio(Base):
    __tablename__ = "portfolios"
    __table_args__ = (
        CheckConstraint(f"code ~ '{CODE_PATTERN}'", name="ck_portfolios_code"),
        # unique among the portfolios that are not archived (an archived one keeps its code)
        CheckConstraint("day_close_minutes BETWEEN 2 AND 60",
                        name="ck_portfolios_day_close_minutes"),
        Index("uq_portfolios_code_live", "code", unique=True,
              postgresql_where=text("status <> 'archived' AND code IS NOT NULL")),
        # (0054) at most one live twin per original
        Index("uq_portfolios_twin_of_live", "twin_of_id", unique=True,
              postgresql_where=text("status <> 'archived' AND twin_of_id IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    # optional short code for the agents (2-6 uppercase letters/digits), e.g. «PRU»
    code: Mapped[str | None] = mapped_column(String(6))
    base_currency: Mapped[str] = mapped_column(String(16), default="EUR")
    leverage: Mapped[Decimal] = mapped_column(NUM, default=Decimal(1))
    maintenance_margin_pct: Mapped[Decimal] = mapped_column(NUM, default=Decimal(50))
    warning_margin_pct: Mapped[Decimal] = mapped_column(NUM, default=Decimal(75))
    slippage_bps: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[PortfolioStatus] = mapped_column(
        str_enum(PortfolioStatus), default=PortfolioStatus.active
    )
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Rome")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    risk_profile_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("risk_profiles.id"))
    reduce_only_reason: Mapped[str | None] = mapped_column(String(64))
    reduce_only_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    broker_link_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("broker_links.id"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_by: Mapped[str | None] = mapped_column(String(128))
    # the status to restore on unarchive (active, reduce_only or locked)
    archived_prior_status: Mapped[str | None] = mapped_column(String(32))
    # R8.13: a locked portfolio a live anomaly was recorded on keeps its lock here (status
    # "locked" and the reason the live one replaced); the TOTP resume restores it
    live_prior_status: Mapped[str | None] = mapped_column(String(16))
    live_prior_reason: Mapped[str | None] = mapped_column(String(64))
    # false: left out of the total (the goals on the total, the dashboard totals); its own
    # goals work as usual (a time-boxed experiment beside the team's portfolios)
    in_totals: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # (0065) the Laboratorio: only lab strategies trade here, never linked to a broker
    lab: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # (0050) a portfolio outside the totals whose data still goes to Sestante's nightly
    # export, tagged `ambito: prova_intraday` (e.g. the intraday test portfolio)
    neurograph_export: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false())
    # intraday, mode A (agent wake on a signal) and mode B (automatic rules): two independent
    # switches, both off by default (intraday.models.day_scope is true if either is on)
    intraday_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false())
    auto_rules_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false())
    intraday_timeframes: Mapped[list[str]] = mapped_column(
        JSONB, default=lambda: ["15m", "1h"],
        server_default=text("'[\"15m\",\"1h\"]'::jsonb"))
    # the agent woken on a signal (mode A); cleared if the agent is deleted
    intraday_wake_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"))
    # minutes before the close at which the safety net closes the day's quantity (both modes)
    day_close_minutes: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_DAY_CLOSE_MINUTES,
        server_default=text(str(DEFAULT_DAY_CLOSE_MINUTES)))
    # mode B: the portfolio's brakes over all its rules (autorules.models.validate_brakes,
    # level "portfolio"; {}: the defaults)
    auto_brakes: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb"))
    # (0054) «Gemelli senza agenti»: the original this hidden simulated twin copies
    # (`smtrading.twins`); None for every other portfolio
    twin_of_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("portfolios.id", name="fk_portfolios_twin_of_id"))
    # (0069) options admitted here (spec opzioni §1): also needs the system switch and the
    # profile's; never on a portfolio linked to eToro or Trading 212
    options_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false())


def live_portfolio_ids() -> Select:
    """The ids of the portfolios that are not archived (for `.in_()` filters)."""
    return select(Portfolio.id).where(Portfolio.status != PortfolioStatus.archived)


def total_portfolio_ids() -> Select:
    """The ids of the portfolios counted in the total: not archived and `in_totals`."""
    return live_portfolio_ids().where(Portfolio.in_totals.is_(True))


def neurograph_portfolio_ids() -> Select:
    """The ids of the portfolios exported to Sestante: not archived, and counted in the
    total or flagged `neurograph_export`."""
    return live_portfolio_ids().where(
        or_(Portfolio.in_totals.is_(True), Portfolio.neurograph_export.is_(True)))


def real_money_portfolio_ids() -> Select:
    """The ids of the live (not archived) portfolios on a real-money link (LIVE_KINDS,
    any live state). Owner 08/12: shown everywhere like the others (charts, lists,
    TV, Telegram), flagged «reale», never summed with the simulated money."""
    return (live_portfolio_ids()
            .join(BrokerLink, BrokerLink.id == Portfolio.broker_link_id)
            .where(BrokerLink.kind.in_(LIVE_KINDS)))


def real_link_portfolio_ids() -> Select:
    """The ids of every portfolio on a real-money link (LIVE_KINDS), archived ones included: the
    complement of the simulated ones, whose Telegram messages say «SIMULATO» (owner 14/12: a
    «Ricerca · …» buy read as real)."""
    return (select(Portfolio.id)
            .join(BrokerLink, BrokerLink.id == Portfolio.broker_link_id)
            .where(BrokerLink.kind.in_(LIVE_KINDS)))


def general_portfolio_ids() -> Select:
    """The ids of the portfolios the portal's general views show (dashboard, Andamento,
    portfolio list and pickers, positions, risk, reports, Fiume, TV, Telegram recaps).
    Owner 09/12, «ora i conti da far apparire ovunque solo quelli reali»: only the
    real-money ones (`real_money_portfolio_ids`); the simulated ones (the Laboratorio, a
    test portfolio) stay reachable from their own pages, archived ones never. The one
    place to change if the general views ever widen again."""
    return real_money_portfolio_ids()


def shown_portfolio_ids() -> Select:
    """The ids of the portfolios a team-wide list shows: the general views'
    (`general_portfolio_ids`, owner 09/12: the real-money ones only)."""
    return general_portfolio_ids()


def river_portfolio_ids() -> Select:
    """The ids of the portfolios drawn in the «Fiume dei flussi»: the general views'
    (`general_portfolio_ids`, owner 09/12: the real-money ones only; until then also the
    Sestante-exported ones and the Laboratorio)."""
    return general_portfolio_ids()


def night_portfolio_ids() -> Select:
    """The ids of the portfolios with night work, listed on «Lavori notturni": the
    real-money ones, the Laboratorio and the live twins; a hidden test portfolio
    (simulated, no link, owner 09/12 «Opzioni prova») has none and stays off the page."""
    return live_portfolio_ids().where(or_(
        Portfolio.id.in_(real_money_portfolio_ids()), Portfolio.lab.is_(True),
        Portfolio.twin_of_id.is_not(None)))


def hidden_portfolio_ids() -> Select:
    """The ids of the hidden test portfolios (owner 09/12, «Opzioni prova»): live,
    simulated (no real-money link), outside the totals, not exported to Sestante, not the
    Laboratorio and not a twin. Shown only on their own pages (detail, the option order
    form) and the configuration pickers; never in the mode banner, the goals' «Modelli»
    and pickers, the agents' and campaigns' pickers, nor in Riconciliazione's main list
    (a collapsed «Portafogli nascosti» group, unless a check found a difference)."""
    return live_portfolio_ids().where(
        Portfolio.in_totals.is_(False), Portfolio.neurograph_export.is_(False),
        Portfolio.lab.is_(False), Portfolio.twin_of_id.is_(None),
        Portfolio.id.not_in(real_money_portfolio_ids()))


def is_hidden_portfolio(p: Portfolio, link: BrokerLink | None) -> bool:
    """`hidden_portfolio_ids` for one portfolio and its broker link (None: no link)."""
    return (p.status != PortfolioStatus.archived and not p.in_totals
            and not p.neurograph_export and not p.lab and p.twin_of_id is None
            and not (link is not None and link.kind in LIVE_KINDS))


def twin_portfolio_ids() -> Select:
    """The ids of the twins («Gemelli senza agenti»), archived ones included."""
    return select(Portfolio.id).where(Portfolio.twin_of_id.is_not(None))


def ensure_not_archived(portfolio: Portfolio) -> Portfolio:
    """PORTFOLIO_ARCHIVED for an archived portfolio: it is read-only."""
    if portfolio.status == PortfolioStatus.archived:
        raise SMTError(
            ErrorCode.PORTFOLIO_ARCHIVED, ARCHIVED_MESSAGE, {"portfolio_id": str(portfolio.id)}
        )
    return portfolio
