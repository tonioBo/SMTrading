"""The options switches (spec opzioni §1), all off by default.

- system: `app_settings["options"] = {"on", "live_on", "short_covered_on"}` (read with a
  process cache of at most 30 s; `set_options_switch` writes and invalidates it);
- risk profile: `risk_profiles.options_enabled` and the `options_*` limits (§8);
- portfolio: `portfolios.options_enabled`.

An order on a `us_option` needs system ∧ profile ∧ portfolio (`options_allowed`); real
money also needs `live_on` (phase 4 only). `us_option` is never implied by an empty
`allowed_asset_classes`.
"""

import logging
import time
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.risk.models import AppSetting

log = logging.getLogger(__name__)

SETTINGS_KEY = "options"
DEFAULT_SETTINGS: dict[str, bool] = {"on": False, "live_on": False, "short_covered_on": False}
CACHE_S = 30.0

OFF_REASON = "opzioni non attive"
PROFILE_REASON = "il profilo non ammette opzioni"
PORTFOLIO_REASON = "il portafoglio non ammette opzioni"


@dataclass(frozen=True)
class OptionsSwitch:
    on: bool = False
    live_on: bool = False
    short_covered_on: bool = False


def parse_switch(raw: Any) -> OptionsSwitch:
    """Only a real `true` turns a level on; anything else (missing, malformed) is off."""
    raw = raw if isinstance(raw, dict) else {}
    return OptionsSwitch(**{k: raw.get(k) is True for k in DEFAULT_SETTINGS})


_cache: tuple[float, OptionsSwitch] | None = None


def invalidate_options_switch() -> None:
    global _cache
    _cache = None


async def options_switch(session: AsyncSession) -> OptionsSwitch:
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < CACHE_S:
        return _cache[1]
    value = parse_switch(await session.scalar(
        select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY)))
    _cache = (now, value)
    return value


def switch_dto(raw: Any) -> dict[str, bool]:
    return asdict(parse_switch(raw))


def clean_switch(changes: dict[str, Any], current: dict[str, bool]) -> dict[str, bool]:
    out = dict(current)
    for key, value in changes.items():
        if key not in DEFAULT_SETTINGS:
            raise SMTError(ErrorCode.INVALID_ORDER, f"opzioni: campo sconosciuto {key}",
                           {"field": f"{SETTINGS_KEY}.{key}"})
        if value is None:
            continue
        if not isinstance(value, bool):
            raise SMTError(ErrorCode.INVALID_ORDER, f"opzioni: {key} deve essere vero o falso",
                           {"field": f"{SETTINGS_KEY}.{key}"})
        out[key] = value
    return out


async def set_options_switch(session: AsyncSession, *, actor: str, **changes: Any) -> OptionsSwitch:
    """Writes the system switch (in the caller's transaction) and drops the cache."""
    current = switch_dto(await session.scalar(
        select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY)))
    value = clean_switch(changes, current)
    stmt = insert(AppSetting).values(key=SETTINGS_KEY, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"],
                                                     set_={"value": value}))
    invalidate_options_switch()
    if value != current:
        log.info("options switch changed by %s: %s -> %s", actor, current, value)
    if current["on"] and not value["on"]:
        n = await cancel_option_opens(session)
        if n:
            log.info("options switched off: %s resting option buys canceled", n)
    return parse_switch(value)


async def cancel_option_opens(session: AsyncSession) -> int:
    """Switching the system off (spec opzioni §1: «solo vendere per chiudere»): every open
    buy on an option is canceled, portfolio by portfolio under its lock (the sells to
    close stay). In the caller's transaction; how many."""
    from smtrading.engine.models import OPEN_STATUSES, Order, OrderSide
    from smtrading.engine.service import cancel_orders
    from smtrading.instruments.models import AssetClass, Instrument
    from smtrading.portfolios.locks import lock_portfolio

    def opens():
        return (select(Order).join(Instrument, Instrument.symbol == Order.symbol)
                .where(Instrument.asset_class == AssetClass.us_option,
                       Order.side == OrderSide.buy, Order.status.in_(OPEN_STATUSES)))

    pids = sorted(set(await session.scalars(opens().with_only_columns(Order.portfolio_id))),
                  key=str)
    n = 0
    for pid in pids:
        await lock_portfolio(session, pid)
        orders = list(await session.scalars(
            opens().where(Order.portfolio_id == pid).order_by(Order.created_at, Order.id)
            .with_for_update(of=Order).execution_options(populate_existing=True)))
        await cancel_orders(session, orders, by="system")
        n += len(orders)
    return n


async def options_allowed(session: AsyncSession, portfolio: Any, profile: Any) -> str | None:
    """None when an option order may be considered at all; else the Italian reason."""
    if not (await options_switch(session)).on:
        return OFF_REASON
    if profile is None or not getattr(profile, "options_enabled", False):
        return PROFILE_REASON
    if not getattr(portfolio, "options_enabled", False):
        return PORTFOLIO_REASON
    return None


# --- the profile's limits (§8) --------------------------------------------------------

# field -> (kind, lower bound, upper bound, bound inclusive)
OPTION_PROFILE_DEFAULTS: dict[str, Any] = {
    "options_enabled": False,
    "options_max_premium_trade_eur": Decimal(200),
    "options_max_pct": Decimal(5),
    "options_max_contracts_order": 5,
    "options_min_dte": 7,
    "options_max_dte": 120,
    "options_max_spread_pct": Decimal(15),
    "options_close_days_before": 1,
    "options_short_covered": False,
}
OPTION_PROFILE_FIELDS = tuple(OPTION_PROFILE_DEFAULTS)
_POSITIVE_DECIMALS = ("options_max_premium_trade_eur", "options_max_pct", "options_max_spread_pct")
_PCT = ("options_max_pct", "options_max_spread_pct")
MAX_DTE, MAX_CONTRACTS, MAX_CLOSE_DAYS = 1000, 1000, 10


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _int(value: Any, field: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise _invalid(field, f"{field} deve essere un intero tra {lo} e {hi}")
    return value


def _dec(value: Any, field: str) -> Decimal:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise _invalid(field, f"{field}: numero non valido") from None
    if not d.is_finite() or d <= 0:
        raise _invalid(field, f"{field} deve essere positivo")
    if field in _PCT and d > 100:
        raise _invalid(field, f"{field} non può superare 100")
    return d


def clean_option_limits(changes: dict[str, Any],
                        current: dict[str, Any] | None = None) -> dict[str, Any]:
    """The `options_*` fields sent (only those), validated against each other and the
    current values. `options_short_covered` stays false until phase 3."""
    out: dict[str, Any] = {}
    for field, value in changes.items():
        if field not in OPTION_PROFILE_DEFAULTS:
            continue
        if value is None:
            raise _invalid(field, f"{field} non può essere nullo")
        if field in ("options_enabled", "options_short_covered"):
            if not isinstance(value, bool):
                raise _invalid(field, f"{field} deve essere vero o falso")
            if field == "options_short_covered" and value:
                raise _invalid(field, "le vendite coperte di opzioni non sono ancora disponibili")
            out[field] = value
        elif field in _POSITIVE_DECIMALS:
            out[field] = _dec(value, field)
        elif field == "options_max_contracts_order":
            out[field] = _int(value, field, 1, MAX_CONTRACTS)
        elif field in ("options_min_dte", "options_max_dte"):
            out[field] = _int(value, field, 0, MAX_DTE)
        elif field == "options_close_days_before":
            out[field] = _int(value, field, 0, MAX_CLOSE_DAYS)
    merged = {**OPTION_PROFILE_DEFAULTS, **(current or {}), **out}
    if merged["options_min_dte"] > merged["options_max_dte"]:
        raise _invalid("options_min_dte", "options_min_dte non può superare options_max_dte")
    return out


def link_refuses_options(link_kind: str | None) -> str | None:
    """A portfolio linked to eToro or Trading 212 cannot admit options (they have none in
    their API); a simulated one or one linked to Alpaca can (spec opzioni §10)."""
    if link_kind is None or link_kind.startswith("alpaca"):
        return None
    return "il broker collegato non ha opzioni: le opzioni non si possono ammettere"
