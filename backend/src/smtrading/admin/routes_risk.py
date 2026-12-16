"""Admin API: risk profiles, interest rates, app settings and the kill switch."""

import re
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.admin.auth import (
    CurrentUser,
    DbSession,
    RedisClient,
    require_access,
    require_user,
    viewer_forbidden,
)
from smtrading.admin.common import _invalid, _transaction
from smtrading.admin.schemas import (
    AppSettingsIn,
    InterestRateIn,
    KillSwitchIn,
    RiskProfileCreateIn,
    RiskProfilePatchIn,
)
from smtrading.agents.service import write_audit
from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.fingerprints import name_warning
from smtrading.common.money import decimal_to_str
from smtrading.engine.service import set_kill_switch_and_cancel
from smtrading.giri import settings as giri_settings
from smtrading.instruments.models import AssetClass
from smtrading.mcp.dto import parse_decimal, parse_enum, to_jsonable
from smtrading.neurograph.sender import GIRI_SETTING
from smtrading.options import switch as options_switch
from smtrading.options.switch import OPTION_PROFILE_FIELDS
from smtrading.paperclip import watchdog_settings
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.risk.models import AppSetting, InterestKind, InterestRate, RiskProfile
from smtrading.risk.profiles import DEFAULT_RISK_PROFILE_NAME
from smtrading.risk.settings import (
    DEFAULT_SPREAD_BPS,
    DEFAULT_STALE_QUOTE_S,
    is_kill_switch_on,
)
from smtrading.sentinel import settings as sentinel_settings
from smtrading.telegram import preopen_settings, weekly_goal, weekly_report_settings
from smtrading.useractivity import context as activity

router = APIRouter(prefix="/api", tags=["risk"], dependencies=[Depends(require_access)])
# protective actions every user may take, viewers included: the kill switch towards «on»
emergency_router = APIRouter(prefix="/api", tags=["risk"], dependencies=[Depends(require_user)])

MAX_NAME_LEN = 128
MAX_DESCRIPTION_LEN = 500
MAX_RATE_PCT = Decimal(1000)
MAX_STALE_S, MAX_SPREAD_BPS = 86_400, 10_000
DEFAULT_TIMEZONE = "Europe/Rome"
_CURRENCY = re.compile(r"^[A-Z0-9]{2,16}$")
PROFILE_FIELDS = (
    "id", "name", "max_order_notional_eur", "max_position_pct", "max_daily_loss_pct",
    "max_daily_loss_eur", "allowed_symbols", "allowed_asset_classes", "allowed_markets",
    "short_allowed", "description", "day_close_limit_margin_pct", *OPTION_PROFILE_FIELDS,
)
_LIMIT_FIELDS = (
    "max_order_notional_eur", "max_position_pct", "max_daily_loss_pct", "max_daily_loss_eur",
)
_LIST_FIELDS = ("allowed_symbols", "allowed_asset_classes", "allowed_markets")
_PCT_FIELDS = ("max_position_pct", "max_daily_loss_pct")
MARGIN_FIELD = "day_close_limit_margin_pct"  # intraday safety net: 0 < x <= MAX_DAY_MARGIN
MAX_DAY_MARGIN = Decimal(5)


# --- risk profiles -------------------------------------------------------------------


def _profile_dto(profile: RiskProfile, portfolios_count: int | None = None) -> dict[str, Any]:
    out = {f: to_jsonable(getattr(profile, f)) for f in PROFILE_FIELDS}
    if portfolios_count is not None:
        out["portfolios_count"] = portfolios_count
    return out


def _duplicate_name(name: str) -> SMTError:
    return SMTError(
        ErrorCode.INVALID_ORDER, "esiste già un profilo con questo nome",
        {"field": "name", "name": name},
    )


def _string_list(values: list[str], field: str) -> list[str]:
    out: list[str] = []
    for v in values:
        cleaned = v.strip()
        if not cleaned or len(cleaned) > 64:
            raise _invalid(field, f"{field}: valore non valido")
        if cleaned not in out:
            out.append(cleaned)
    return out


async def _validated_profile(
    session: AsyncSession, raw: dict[str, Any], exclude: UUID | None
) -> dict[str, Any]:
    name = (raw["name"] or "").strip()
    if not name or len(name) > MAX_NAME_LEN:
        raise _invalid("name", f"il nome deve avere da 1 a {MAX_NAME_LEN} caratteri")
    out: dict[str, Any] = {"name": name, "short_allowed": bool(raw["short_allowed"])}
    description = (raw.get("description") or "").strip()
    if len(description) > MAX_DESCRIPTION_LEN:
        raise _invalid(
            "description", f"la descrizione non può superare {MAX_DESCRIPTION_LEN} caratteri"
        )
    out["description"] = description or None
    for f in _LIMIT_FIELDS:
        value = parse_decimal(raw[f], f)
        if value is not None and value <= 0:
            raise _invalid(f, f"{f} deve essere positivo")
        if value is not None and f in _PCT_FIELDS and value > 100:
            raise _invalid(f, f"{f} non può superare 100")
        out[f] = value
    for f in _LIST_FIELDS:
        out[f] = _string_list(raw[f], f)
    if raw.get(MARGIN_FIELD) is not None:  # absent on a creation: the default (0.5)
        margin = parse_decimal(raw[MARGIN_FIELD], MARGIN_FIELD)
        if not 0 < margin <= MAX_DAY_MARGIN:  # type: ignore[operator]
            raise _invalid(MARGIN_FIELD, f"{MARGIN_FIELD} deve essere maggiore di 0 e al "
                                         f"massimo {MAX_DAY_MARGIN}")
        out[MARGIN_FIELD] = margin
    for cls in out["allowed_asset_classes"]:
        parse_enum(AssetClass, cls, "allowed_asset_classes")
    out.update(options_switch.clean_option_limits(
        {f: raw[f] for f in OPTION_PROFILE_FIELDS if raw.get(f) is not None}))
    taken = select(RiskProfile.id).where(RiskProfile.name == name)
    if exclude is not None:
        taken = taken.where(RiskProfile.id != exclude)
    if await session.scalar(taken.limit(1)) is not None:
        raise _duplicate_name(name)
    return out


@router.get("/risk-profiles")
async def list_risk_profiles(session: DbSession) -> list[dict]:
    """With `portfolios_count`: the live (non-archived) portfolios using each profile; a
    portfolio without a profile counts for Default (its effective profile)."""
    rows = list(await session.scalars(select(RiskProfile).order_by(RiskProfile.name)))
    counts = dict((await session.execute(
        select(Portfolio.risk_profile_id, func.count())
        .where(Portfolio.status != PortfolioStatus.archived)
        .group_by(Portfolio.risk_profile_id)
    )).all())
    out = []
    for p in rows:
        n = counts.get(p.id, 0)
        if p.name == DEFAULT_RISK_PROFILE_NAME:
            n += counts.get(None, 0)
        out.append(_profile_dto(p, n))
    return out


@router.post("/risk-profiles")
async def create_risk_profile(
    body: RiskProfileCreateIn, session: DbSession, redis: RedisClient
) -> dict:
    raw = body.model_dump()
    try:
        async with _transaction(session, redis):
            profile = RiskProfile(**await _validated_profile(session, raw, None))
            session.add(profile)
            await session.flush()
    except IntegrityError:  # a concurrent creation with the same name won the race
        raise _duplicate_name(raw["name"].strip()) from None
    return {**_profile_dto(profile), "name_warning": name_warning(profile.name)}


@router.patch("/risk-profiles/{profile_id}")
async def patch_risk_profile(
    profile_id: UUID, body: RiskProfilePatchIn, session: DbSession, redis: RedisClient
) -> dict:
    """Only the fields sent change (a limit sent as null removes it)."""
    profile = await session.get(RiskProfile, profile_id)
    if profile is None:
        raise SMTError(
            ErrorCode.NOT_FOUND, "profilo di rischio non trovato", {"profile_id": str(profile_id)}
        )
    raw = {f: getattr(profile, f) for f in PROFILE_FIELDS if f != "id"}
    for f in (*_LIMIT_FIELDS, MARGIN_FIELD):
        raw[f] = None if raw[f] is None else decimal_to_str(raw[f])
    for f in body.model_fields_set:
        raw[f] = getattr(body, f)
    for f in ("name", "short_allowed", MARGIN_FIELD,
              *_LIST_FIELDS, *OPTION_PROFILE_FIELDS):
        if raw[f] is None:
            raise _invalid(f, f"{f} non può essere nullo")
    try:
        async with _transaction(session, redis):
            for key, value in (await _validated_profile(session, raw, profile_id)).items():
                setattr(profile, key, value)
            await session.flush()
    except IntegrityError:
        raise _duplicate_name(str(raw["name"]).strip()) from None
    return {**_profile_dto(profile), "name_warning": name_warning(profile.name)}


# --- interest rates ------------------------------------------------------------------


def _rate_dto(rate: InterestRate) -> dict[str, Any]:
    return {
        "kind": rate.kind.value, "key": rate.key, "annual_pct": to_jsonable(rate.annual_pct),
    }


async def _rates(session: AsyncSession) -> list[dict]:
    rows = await session.scalars(select(InterestRate).order_by(InterestRate.kind, InterestRate.key))
    return [_rate_dto(r) for r in rows]


@router.get("/interest-rates")
async def get_interest_rates(session: DbSession) -> list[dict]:
    return await _rates(session)


@router.put("/interest-rates")
async def put_interest_rates(
    body: list[InterestRateIn], session: DbSession, redis: RedisClient
) -> list[dict]:
    """Replace the whole table. Loan keys are currencies (or "*", the required fallback),
    borrow keys are asset classes."""
    rows: list[dict[str, Any]] = []
    seen: set[tuple[InterestKind, str]] = set()
    for item in body:
        kind = parse_enum(InterestKind, item.kind, "kind")
        key = item.key.strip()
        if kind == InterestKind.borrow:
            parse_enum(AssetClass, key, "key")
        elif key != "*" and not _CURRENCY.match(key):
            raise _invalid("key", "valuta non valida")
        if (kind, key) in seen:
            raise _invalid("key", f"tasso duplicato: {kind.value} {key}")
        seen.add((kind, key))
        pct = parse_decimal(item.annual_pct, "annual_pct")
        if pct is None or not 0 <= pct <= MAX_RATE_PCT:
            raise _invalid("annual_pct", f"annual_pct deve essere tra 0 e {MAX_RATE_PCT}")
        rows.append({"kind": kind, "key": key, "annual_pct": pct})
    if (InterestKind.loan, "*") not in seen:
        raise _invalid("key", 'manca il tasso di ripiego dei prestiti ("*")')
    async with _transaction(session, redis):
        await session.execute(delete(InterestRate))
        await session.execute(insert(InterestRate).values(rows))
    return await _rates(session)


# --- app settings --------------------------------------------------------------------


def _hide_mode(value: Any) -> bool:
    return bool(value.get("on", True)) if isinstance(value, dict) else True


async def _app_settings(session: AsyncSession) -> dict[str, Any]:
    stored = dict((await session.execute(select(AppSetting.key, AppSetting.value))).all())
    stale = {**DEFAULT_STALE_QUOTE_S, **(stored.get("stale_quote_s") or {})}
    spread = {**DEFAULT_SPREAD_BPS, **(stored.get("default_spread_bps") or {})}
    return {
        "stale_quote_s": stale,
        "default_spread_bps": spread,
        "timezone": stored.get("timezone") or DEFAULT_TIMEZONE,
        "mcp_hide_mode": _hide_mode(stored.get("mcp_hide_mode")),
        "weekly_goal": weekly_goal.weekly_goal_dto(await weekly_goal.load_weekly_goal(session)),
        "preopen_check": preopen_settings.preopen_dto(
            stored.get(preopen_settings.SETTINGS_KEY)),
        "handoff_watchdog": watchdog_settings.watchdog_dto(
            stored.get(watchdog_settings.SETTINGS_KEY)),
        "weekly_report_pdf": weekly_report_settings.weekly_report_dto(
            stored.get(weekly_report_settings.SETTINGS_KEY)),
        "system_sentinel": sentinel_settings.sentinel_dto(
            stored.get(sentinel_settings.SETTINGS_KEY)),
        "options": options_switch.switch_dto(stored.get(options_switch.SETTINGS_KEY)),
        "giri_controllati": giri_settings.giri_controllati_dto(stored.get(giri_settings.SETTINGS_KEY)),
        "neurograph_giri": giri_settings.giri_dto(stored.get(GIRI_SETTING)),
    }


def _per_class(values: dict[str, int], field: str, lo: int, hi: int) -> dict[str, int]:
    for cls, v in values.items():
        parse_enum(AssetClass, cls, field)
        if isinstance(v, bool) or not lo <= v <= hi:
            raise _invalid(field, f"{field}.{cls} deve essere un intero tra {lo} e {hi}")
    return values


async def _store_setting(session: AsyncSession, key: str, value: Any) -> None:
    stmt = insert(AppSetting).values(key=key, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))


@router.get("/settings/app")
async def get_app_settings(session: DbSession) -> dict:
    return await _app_settings(session)


@router.put("/settings/app")
async def put_app_settings(
    body: AppSettingsIn, session: DbSession, redis: RedisClient, user: CurrentUser,
) -> dict:
    updates: dict[str, Any] = {}
    current = await _app_settings(session)
    if body.stale_quote_s is not None:
        new = _per_class(body.stale_quote_s, "stale_quote_s", 1, MAX_STALE_S)
        updates["stale_quote_s"] = {**current["stale_quote_s"], **new}
    if body.default_spread_bps is not None:
        new = _per_class(body.default_spread_bps, "default_spread_bps", 0, MAX_SPREAD_BPS)
        updates["default_spread_bps"] = {**current["default_spread_bps"], **new}
    if body.timezone is not None:
        try:
            ZoneInfo(body.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise _invalid("timezone", "fuso orario non valido") from None
        updates["timezone"] = body.timezone
    if body.mcp_hide_mode is not None:
        updates["mcp_hide_mode"] = {"on": body.mcp_hide_mode}
    weekly = None
    if body.weekly_goal is not None:  # «the weekly goal» (goals.service.weekly_goal)
        weekly = weekly_goal.clean_weekly_goal(body.weekly_goal.model_dump(),
                                               current["weekly_goal"])
    if body.preopen_check is not None:
        updates[preopen_settings.SETTINGS_KEY] = preopen_settings.clean_preopen(
            body.preopen_check.model_dump(), current["preopen_check"])
    if body.handoff_watchdog is not None:
        updates[watchdog_settings.SETTINGS_KEY] = watchdog_settings.clean_watchdog(
            body.handoff_watchdog.model_dump(), current["handoff_watchdog"])
    if body.weekly_report_pdf is not None:
        updates[weekly_report_settings.SETTINGS_KEY] = weekly_report_settings.clean_weekly_report(
            body.weekly_report_pdf.model_dump(), current["weekly_report_pdf"])
    if body.system_sentinel is not None:
        updates[sentinel_settings.SETTINGS_KEY] = sentinel_settings.clean_sentinel(
            body.system_sentinel.model_dump(), current["system_sentinel"])
    if body.giri_controllati is not None:
        # the stored value, not the page's {on}: `since` must survive a save (revisione 16/12)
        stored_giri = await session.scalar(
            select(AppSetting.value).where(AppSetting.key == giri_settings.SETTINGS_KEY))
        updates[giri_settings.SETTINGS_KEY] = giri_settings.clean_giri(
            body.giri_controllati.model_dump(), stored_giri if isinstance(stored_giri, dict) else {})
    if body.neurograph_giri is not None:
        updates[GIRI_SETTING] = giri_settings.clean_giri(
            body.neurograph_giri.model_dump(), current["neurograph_giri"])
    options = None
    if body.options is not None:
        options = options_switch.clean_switch(body.options, current["options"])
        for key in ("live_on", "short_covered_on"):  # phases 3-4, Matteo's decision
            if options[key] and not current["options"][key]:
                raise _invalid(f"options.{key}", "interruttore non ancora disponibile: "
                                                 "decisione di Matteo attesa")
    async with _transaction(session, redis):
        for key, value in updates.items():
            await _store_setting(session, key, value)
        if options is not None and options != current["options"]:
            await options_switch.set_options_switch(session, actor=user.email, **options)
            activity.set_action("options.switch")
        if weekly is not None:
            today = datetime.now(ZoneInfo(get_settings().tz)).date()
            await weekly_goal.store_weekly_goal(session, weekly, today)
    return await _app_settings(session)


# --- kill switch ---------------------------------------------------------------------


@router.get("/kill-switch")
async def get_kill_switch(session: DbSession) -> dict:
    return {"on": await is_kill_switch_on(session)}


@emergency_router.post("/kill-switch")
async def post_kill_switch(
    body: KillSwitchIn, user: CurrentUser, session: DbSession, redis: RedisClient
) -> dict:
    """The `kill_switch` event goes out after the commit (post-commit dispatch). A viewer
    may only turn it on. Who flipped it is in the audit log (`admin:kill_switch`); the
    events keep `by="admin"` (agents never see portal emails)."""
    if not body.on and not user.is_admin:
        raise viewer_forbidden()
    async with _transaction(session, redis):
        canceled = await set_kill_switch_and_cancel(
            session, body.on, cancel_open=body.cancel_open, by="admin"
        )
        await write_audit(
            session, agent_id=None, method="admin:kill_switch",
            params={"by": user.email, "role": user.role, "on": body.on,
                    "cancel_open": body.cancel_open, "canceled": canceled},
            outcome="ok", latency_ms=0,
        )
    return {"on": body.on, "canceled": canceled}
