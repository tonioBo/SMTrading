"""The Sperimentatore's usage guard (owner, 08/12): over a threshold of the subscription's
WEEKLY usage, or over a threshold of its 5-HOUR usage, the nightly research («Sera del
Laboratorio») stops until that window resets.

The guard itself runs on the host (~/smtrading-tools/sperimentatore_guard.py, every 20
minutes: it reads the usage and switches the Paperclip routine trigger); here are only:

- the thresholds, `app_settings["lab_usage_guard"]` = {"threshold": N, "five_hour_threshold":
  M}: N weekly, an integer THRESHOLD_MIN–THRESHOLD_MAX, default DEFAULT_THRESHOLD; M of the
  5-hour window, an integer FIVE_HOUR_MIN–FIVE_HOUR_MAX, default DEFAULT_FIVE_HOUR (a value
  stored without it: the default); set by an admin on the portal (PUT /api/lab/guard), read by
  the host guard (`python -m smtrading.cli lab-guard threshold`);
- the last report, `app_settings["lab_usage_guard_state"]` = {week_pct, week_resets_at,
  five_hour_pct, five_hour_resets_at, fetched_at (when the usage numbers were read at their
  source), state (attiva | pausa | spenta: off by hand, not by the guard), since, reason,
  paused_for (week | five_hour: the window that paused it, only with «pausa»), checked_at
  (when the report arrived)}; written by the host guard (`lab-guard report --state
  JSON`), shown on /sperimentatore and on the TV «Sperimentatore» screen. Every field is
  optional: a report of the usage numbers alone (a future usage fetcher) keeps the guard's
  state, since and reason.
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.risk.models import AppSetting

SETTINGS_KEY = "lab_usage_guard"
STATE_KEY = "lab_usage_guard_state"
DEFAULT_THRESHOLD = 70
THRESHOLD_MIN = 30
THRESHOLD_MAX = 100
DEFAULT_FIVE_HOUR = 95
FIVE_HOUR_MIN = 50
FIVE_HOUR_MAX = 100
FIVE_HOUR_KEY = "five_hour_threshold"
PAUSED_FOR = ("week", "five_hour")
STATES = ("attiva", "pausa", "spenta")
REASON_MAX = 200
# the usage numbers older than this get a warning on the page
DATA_OLD_MIN = 30
# the guard runs every 20 minutes: a report older than this means the guard is not running
STALE_AFTER = timedelta(minutes=60)


def _invalid(message: str, field: str = SETTINGS_KEY) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def parse_threshold(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (
            THRESHOLD_MIN <= value <= THRESHOLD_MAX):
        raise _invalid(f"soglia del consumo: un numero intero da {THRESHOLD_MIN} a "
                       f"{THRESHOLD_MAX}")
    return value


def parse_five_hour_threshold(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (
            FIVE_HOUR_MIN <= value <= FIVE_HOUR_MAX):
        raise _invalid(f"soglia del consumo delle 5 ore: un numero intero da {FIVE_HOUR_MIN} a "
                       f"{FIVE_HOUR_MAX}")
    return value


def stored_threshold(raw: Any) -> int:
    try:
        return parse_threshold(raw.get("threshold") if isinstance(raw, dict) else None)
    except SMTError:
        return DEFAULT_THRESHOLD


def stored_five_hour_threshold(raw: Any) -> int:
    try:
        return parse_five_hour_threshold(raw.get(FIVE_HOUR_KEY) if isinstance(raw, dict)
                                         else None)
    except SMTError:
        return DEFAULT_FIVE_HOUR


def stored_settings(raw: Any) -> dict[str, int]:
    return {"threshold": stored_threshold(raw), FIVE_HOUR_KEY: stored_five_hour_threshold(raw)}


def merge_settings(raw: Any, change: Any) -> dict[str, int]:
    """The stored thresholds with `change` ({threshold?, five_hour_threshold?}, at least one;
    None = not given) applied, each validated."""
    if not isinstance(change, dict):
        raise _invalid("soglie del consumo: corpo non valido")
    given = {k: v for k, v in change.items() if k in ("threshold", FIVE_HOUR_KEY)
             and v is not None}
    if not given:
        raise _invalid("soglie del consumo: nessuna soglia indicata")
    out = stored_settings(raw)
    if "threshold" in given:
        out["threshold"] = parse_threshold(given["threshold"])
    if FIVE_HOUR_KEY in given:
        out[FIVE_HOUR_KEY] = parse_five_hour_threshold(given[FIVE_HOUR_KEY])
    return out


def _bad(field: str):
    raise _invalid(f"rapporto della guardia: {field} non valido", STATE_KEY)


def _iso(value: Any, field: str) -> str | None:
    if value is None:
        return None
    try:
        at = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        at = None
    if at is None or at.tzinfo is None:
        _bad(field)
    return at.isoformat()


def _pct(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 100:
        _bad(field)
    return value


USAGE_PCT = ("week_pct", "five_hour_pct")
USAGE_AT = ("week_resets_at", "five_hour_resets_at", "fetched_at")


def clean_report(body: Any, previous: Any, now: datetime) -> dict[str, Any]:
    """A report validated. Without `state` the previous state, since and reason stay; with it,
    `since` is the report's, else carried from `previous` while the state stays the same,
    else now. `checked_at` is always now."""
    if not isinstance(body, dict):
        _bad("corpo")
    prev = previous if isinstance(previous, dict) else {}
    out: dict[str, Any] = {k: _pct(body.get(k), k) for k in USAGE_PCT}
    out |= {k: _iso(body.get(k), k) for k in USAGE_AT}
    if "state" not in body:
        state = prev.get("state") if prev.get("state") in STATES else None
        out |= {"state": state, "since": prev.get("since") if state else None,
                "reason": prev.get("reason") if state else None,
                "paused_for": prev.get("paused_for") if state == "pausa"
                and prev.get("paused_for") in PAUSED_FOR else None}
    else:
        state = body["state"]
        if state not in STATES:
            _bad("state")
        since = _iso(body.get("since"), "since")
        if since is None:
            since = prev.get("since") if prev.get("state") == state and prev.get("since") \
                else now.isoformat()
        reason = body.get("reason")
        paused_for = body.get("paused_for")
        if paused_for is not None and paused_for not in PAUSED_FOR:
            _bad("paused_for")
        out |= {"state": state, "since": since,
                "reason": str(reason)[:REASON_MAX] if reason else None,
                "paused_for": paused_for if state == "pausa" else None}
    out["checked_at"] = now.isoformat()
    return out


def _age_min(at: Any, now: datetime) -> int | None:
    try:
        return int((now - datetime.fromisoformat(at)).total_seconds() // 60)
    except (TypeError, ValueError):
        return None


def guard_dto(threshold_raw: Any, report_raw: Any, now: datetime) -> dict[str, Any]:
    r = report_raw if isinstance(report_raw, dict) else {}
    state = r.get("state") if r.get("state") in STATES else None
    age = _age_min(r.get("fetched_at"), now)
    checked = _age_min(r.get("checked_at"), now)
    return {"threshold": stored_threshold(threshold_raw), "threshold_min": THRESHOLD_MIN,
            "threshold_max": THRESHOLD_MAX,
            FIVE_HOUR_KEY: stored_five_hour_threshold(threshold_raw),
            "five_hour_threshold_min": FIVE_HOUR_MIN, "five_hour_threshold_max": FIVE_HOUR_MAX,
            **{k: r.get(k) for k in USAGE_PCT + USAGE_AT},
            "data_age_min": age, "data_old": age is None or age > DATA_OLD_MIN,
            "state": state, "since": r.get("since") if state else None,
            "reason": r.get("reason") if state else None,
            "paused_for": r.get("paused_for") if state == "pausa"
            and r.get("paused_for") in PAUSED_FOR else None,
            "checked_at": r.get("checked_at") if checked is not None else None,
            "stale": checked is None or checked > STALE_AFTER.total_seconds() // 60}


async def _raw(session: AsyncSession, key: str) -> Any:
    return await session.scalar(select(AppSetting.value).where(AppSetting.key == key))


async def load_threshold(session: AsyncSession) -> int:
    return stored_threshold(await _raw(session, SETTINGS_KEY))


async def load_settings(session: AsyncSession) -> dict[str, int]:
    """{threshold, five_hour_threshold}: what the host guard reads (`lab-guard threshold`)."""
    return stored_settings(await _raw(session, SETTINGS_KEY))


async def load_guard(session: AsyncSession, now: datetime) -> dict[str, Any]:
    return guard_dto(await _raw(session, SETTINGS_KEY), await _raw(session, STATE_KEY), now)


async def _store(session: AsyncSession, key: str, value: dict[str, Any]) -> None:
    stmt = insert(AppSetting).values(key=key, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"],
                                                     set_={"value": value}))


async def store_threshold(session: AsyncSession, value: Any) -> int:
    """The weekly threshold alone (the 5-hour one kept)."""
    return (await store_settings(session, {"threshold": value}))["threshold"]


async def store_settings(session: AsyncSession, change: Any) -> dict[str, int]:
    """{threshold?, five_hour_threshold?} validated and merged into the stored ones."""
    out = merge_settings(await _raw(session, SETTINGS_KEY), change)
    await _store(session, SETTINGS_KEY, out)
    return out


async def store_report(session: AsyncSession, body: Any, now: datetime) -> dict[str, Any]:
    state = clean_report(body, await _raw(session, STATE_KEY), now)
    await _store(session, STATE_KEY, state)
    return state
