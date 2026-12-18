import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StrictBool, StrictInt

ShortStr = Annotated[str, Field(max_length=256)]
TotpCode = Annotated[str, Field(max_length=16)]


class LoginIn(BaseModel):
    email: ShortStr
    password: ShortStr
    totp: TotpCode | None = None


class TotpCodeIn(BaseModel):
    code: TotpCode


class PasswordChangeIn(BaseModel):
    current: ShortStr
    new: ShortStr


class AdminOut(BaseModel):
    email: str
    totp_enabled: bool
    role: str
    must_change_password: bool


class UserCreateIn(BaseModel):
    email: ShortStr
    role: ShortStr
    totp: TotpCode | None = None  # the actor's code, needed to create an admin


class UserRoleIn(BaseModel):
    role: ShortStr
    totp: TotpCode | None = None  # the actor's code, needed to promote to admin


class StepUpIn(BaseModel):
    totp: TotpCode | None = None  # the actor's code, needed to reset an admin's password


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


# --- portfolios ----------------------------------------------------------------------
# Money and ratios travel as strings (ints accepted); they are parsed with
# mcp.dto.parse_decimal, never through float.
Num = str | int


class PortfolioCreateIn(BaseModel):
    name: str
    initial_cash: Num
    base_currency: str = "EUR"
    leverage: Num = 1
    slippage_bps: int = 0
    timezone: str = "Europe/Rome"
    risk_profile_id: uuid.UUID | None = None
    in_totals: StrictBool = True
    code: str | None = None  # the agents' short code; empty/null: none


class PortfolioPatchIn(BaseModel):
    """Only the fields present in the request are changed (`model_fields_set`). Unknown
    fields are ignored: `max_day_trades_5d`, `intraday_max_wakes_per_hour` and
    `intraday_max_wakes_day` (caps removed on 03/12/2026) sent by an old client are dropped
    without an error."""

    name: str | None = None
    leverage: Num | None = None
    maintenance_margin_pct: Num | None = None
    warning_margin_pct: Num | None = None
    slippage_bps: int | None = None
    risk_profile_id: uuid.UUID | None = None
    timezone: str | None = None
    status: str | None = None
    # false: left out of the total (goals on the total, dashboard totals)
    in_totals: StrictBool | None = None
    # true: a portfolio outside the totals still goes to Sestante's nightly export,
    # tagged «prova_intraday» (e.g. the agents' day-trading portfolio)
    neurograph_export: StrictBool | None = None
    code: str | None = None  # the agents' short code; empty/null clears it
    # intraday (mode A and the mode B switch); checked in routes_portfolios
    intraday_enabled: StrictBool | None = None
    auto_rules_enabled: StrictBool | None = None
    intraday_timeframes: list[str] | None = None
    intraday_wake_agent_id: uuid.UUID | None = None  # null: nobody is woken
    day_close_minutes: StrictInt | None = None
    # mode B: the portfolio's brakes (autorules.models.validate_brakes, level "portfolio");
    # decimals as strings, null or {}: the defaults
    auto_brakes: dict[str, Any] | None = None
    # options admitted (spec opzioni §1); refused on a portfolio linked to eToro/T212
    options_enabled: StrictBool | None = None


class CashMoveIn(BaseModel):
    amount: Num
    currency: str | None = None  # default: the portfolio base currency
    reason: str | None = None


class BrokerFeeIn(BaseModel):
    """A broker fee the sync missed, booked by hand (POST /portfolios/{id}/broker-fees)."""
    amount: Num
    currency: Annotated[str, Field(max_length=16)]
    reason: Annotated[str, Field(max_length=500)]
    order_id: uuid.UUID | None = None
    totp: TotpCode | None = None  # a real-money portfolio: the step-up code


class ReverseIn(BaseModel):
    reason: str = ""


class ResetIn(BaseModel):
    new_cash: Num
    currency: str = "EUR"
    reason: str = ""


# --- agents, fees, risk, settings ------------------------------------------------------


class AgentCreateIn(BaseModel):
    name: str


class AgentPatchIn(BaseModel):
    """Only the fields present in the request are changed (`model_fields_set`)."""

    active: bool | None = None
    can_notify: bool | None = None
    can_halt: bool | None = None


class AgentPortfolioIn(BaseModel):
    portfolio_id: uuid.UUID
    permission: str


class FeeTierIn(BaseModel):
    up_to: Num | None = None
    pct: Num


class FeeRuleCreateIn(BaseModel):
    name: str
    scope: str = "global"
    scope_ref: str | None = None
    asset_class: str | None = None  # portfolio scope only (null: every class)
    side: str = "both"
    currency: str = "EUR"
    fixed: Num = 0
    pct: Num = 0
    min_fee: Num | None = None
    max_fee: Num | None = None
    tiers: list[FeeTierIn] | None = None
    fx_pct: Num = 0
    per_lot: Num = 0  # per lot of the instrument (per option contract)
    priority: int = 0
    active: bool = True


class FeeRulePatchIn(BaseModel):
    """Only the fields present in the request are changed (`model_fields_set`)."""

    name: str | None = None
    scope: str | None = None
    scope_ref: str | None = None
    asset_class: str | None = None
    side: str | None = None
    currency: str | None = None
    fixed: Num | None = None
    pct: Num | None = None
    min_fee: Num | None = None
    max_fee: Num | None = None
    tiers: list[FeeTierIn] | None = None
    fx_pct: Num | None = None
    per_lot: Num | None = None
    priority: int | None = None
    active: bool | None = None


class FeeSimulateIn(BaseModel):
    portfolio_id: uuid.UUID
    symbol: str
    side: str
    qty: Num | None = None
    notional: Num | None = None


class FeeRuleSimulateIn(BaseModel):
    """The rule that wins for (portfolio, asset class, side) and its fees on `notional`,
    expressed in the instrument `currency`."""

    portfolio_id: uuid.UUID
    asset_class: str
    side: str
    notional: Num
    currency: str


class FeePresetApplyIn(BaseModel):
    """The broker kind whose fee preset becomes the portfolio's fee rule."""

    broker_kind: str


class RiskProfileCreateIn(BaseModel):
    name: str
    max_order_notional_eur: Num | None = None
    max_position_pct: Num | None = None
    max_daily_loss_pct: Num | None = None
    max_daily_loss_eur: Num | None = None
    allowed_symbols: list[str] = []
    allowed_asset_classes: list[str] = []
    allowed_markets: list[str] = []
    short_allowed: bool = True
    description: str | None = None
    # max_live_orders_per_hour (the R8.1 fuse) removed 03/12/2026: ignored if sent
    # options (spec opzioni §8), validated in options.switch.clean_option_limits
    options_enabled: StrictBool | None = None
    options_max_premium_trade_eur: Num | None = None
    options_max_pct: Num | None = None
    options_max_contracts_order: StrictInt | None = None
    options_min_dte: StrictInt | None = None
    options_max_dte: StrictInt | None = None
    options_max_spread_pct: Num | None = None
    options_close_days_before: StrictInt | None = None
    options_short_covered: StrictBool | None = None


class RiskProfilePatchIn(BaseModel):
    """Only the fields present in the request are changed (`model_fields_set`)."""

    name: str | None = None
    max_order_notional_eur: Num | None = None
    max_position_pct: Num | None = None
    max_daily_loss_pct: Num | None = None
    max_daily_loss_eur: Num | None = None
    allowed_symbols: list[str] | None = None
    allowed_asset_classes: list[str] | None = None
    allowed_markets: list[str] | None = None
    short_allowed: bool | None = None
    description: str | None = None
    day_close_limit_margin_pct: Num | None = None  # 0 < x <= 5
    # options (spec opzioni §8), validated in options.switch.clean_option_limits
    options_enabled: StrictBool | None = None
    options_max_premium_trade_eur: Num | None = None
    options_max_pct: Num | None = None
    options_max_contracts_order: StrictInt | None = None
    options_min_dte: StrictInt | None = None
    options_max_dte: StrictInt | None = None
    options_max_spread_pct: Num | None = None
    options_close_days_before: StrictInt | None = None
    options_short_covered: StrictBool | None = None


class InterestRateIn(BaseModel):
    kind: str
    key: str
    annual_pct: Num


class WeeklyGoalIn(BaseModel):
    on: StrictBool | None = None
    pct: Num | None = None


class PreopenCheckIn(BaseModel):
    on: StrictBool | None = None
    at: str | None = None  # HH:MM, local time


class HandoffWatchdogIn(BaseModel):
    on: StrictBool | None = None


class WeeklyReportIn(BaseModel):
    on: StrictBool | None = None
    weekday: StrictInt | None = None  # Monday = 0
    at: str | None = None  # HH:MM, local time


class SystemSentinelIn(BaseModel):
    on: StrictBool | None = None


class OnOffIn(BaseModel):
    on: StrictBool | None = None


class GiriIn(BaseModel):
    on: StrictBool | None = None
    # {"risk_manager": ["09:00"], "portfolio_manager": ["09:05", ...]}: validated in giri.settings
    sempre: Any = None
    # an entry signal the PM already saw does not start its check runs (giri.segnali), default on
    solo_segnali_nuovi: StrictBool | None = None


class AppSettingsIn(BaseModel):
    """Per asset class maps and the default timezone; absent fields are left unchanged,
    a present map is merged class by class (and so are `weekly_goal`, `preopen_check`,
    `handoff_watchdog`, `weekly_report_pdf`, `system_sentinel`)."""

    stale_quote_s: dict[str, StrictInt] | None = None
    default_spread_bps: dict[str, StrictInt] | None = None
    timezone: str | None = None
    mcp_hide_mode: StrictBool | None = None
    weekly_goal: WeeklyGoalIn | None = None
    preopen_check: PreopenCheckIn | None = None
    handoff_watchdog: HandoffWatchdogIn | None = None
    weekly_report_pdf: WeeklyReportIn | None = None
    system_sentinel: SystemSentinelIn | None = None
    # E19 «giri semplici»: the control before the RM/PM runs, and their count in the export to Sestante
    giri_controllati: GiriIn | None = None
    neurograph_giri: OnOffIn | None = None
    # the options system switch (spec opzioni §1): {"on"}; live_on and short_covered_on
    # stay off in phase 1 (validated in options.switch)
    options: dict[str, Any] | None = None


class NeurographRaccoltaIn(BaseModel):
    """«Raccolta per il Sestante» (neurograph.raccolta); absent fields are left unchanged."""

    on: StrictBool | None = None
    capacita: list[Annotated[str, Field(max_length=32)]] | None = Field(None, max_length=20)
    fornitori_esclusi: list[Annotated[str, Field(max_length=64)]] | None = Field(
        None, max_length=50)


class NeurographStoricoIn(BaseModel):
    """«Storico» for Sestante (storico.neurograph); absent fields are left unchanged."""

    on: StrictBool | None = None
    tipi: list[Annotated[str, Field(max_length=16)]] | None = Field(None, max_length=10)


class KillSwitchIn(BaseModel):
    on: bool
    cancel_open: bool = False


# --- automatic rules (mode B) ----------------------------------------------------------
# decimal parameters and brakes travel as strings (ints accepted); a JSON float is refused
# (routes_auto_rules), never read through float


class AutoRuleCreateIn(BaseModel):
    portfolio_id: uuid.UUID
    symbol: ShortStr
    model: ShortStr
    params: dict[str, Any] = Field(default_factory=dict)
    qty: Num | None = None
    notional: Num | None = None
    brakes: dict[str, Any] | None = None  # null: the rule level's defaults


class AutoRulePatchIn(BaseModel):
    """What is sent replaces the current version's value (`params`, `brakes` whole)."""

    params: dict[str, Any] | None = None
    qty: Num | None = None
    notional: Num | None = None
    brakes: dict[str, Any] | None = None


class AutoRulePauseIn(BaseModel):
    reason: Annotated[str, Field(max_length=200)] | None = None


class AutoBacktestIn(BaseModel):
    symbol: ShortStr | None = None
    symbols: list[ShortStr] | None = None  # instead of `symbol`, at most 5
    model: ShortStr
    params: dict[str, Any] = Field(default_factory=dict)
    qty: Num | None = None
    notional: Num | None = None
    from_: ShortStr = Field(alias="from")  # YYYY-MM-DD (from midnight UTC) or ISO 8601
    to: ShortStr  # YYYY-MM-DD (the whole day, UTC) or ISO 8601
    spread_pct: Num = "0.05"
    delay_s: StrictInt = 1
    fee_rule: Literal["broker", "zero"] = "broker"
    # the broker's fees: the fee rules of this portfolio, or the preset of this link
    portfolio_id: uuid.UUID | None = None
    broker_link_id: uuid.UUID | None = None


class LabGuardIn(BaseModel):
    """The Sperimentatore's usage guard: the weekly usage % and the 5-hour usage % over which
    the nightly research stops, either or both (lab.guard; the ranges and «at least one» are
    checked there, a 400 with its message)."""

    threshold: StrictInt | None = None
    five_hour_threshold: StrictInt | None = None
