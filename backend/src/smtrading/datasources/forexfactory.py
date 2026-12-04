"""ForexFactory's economic calendar of the week (`get_economic_calendar`).

The public, unofficial JSON file of the week (no key): a list of
`{title, country, date, impact, forecast, previous}`, where `country` is the currency
(`USD`, `EUR`… or `All`), `date` an ISO time with the New York offset and `impact`
Low | Medium | High | Holiday | Non-Economic. The actual value is not in the file.

The file is read **at most once an hour**: a Redis gate (`SET NX EX 3600`, shared by the
api and worker processes) plus a per-process guard when Redis is down. Every read keeps a
copy (Redis 8 days, and in memory); a failed read keeps serving the last copy (`stale`)
and waits the rest of the hour. With no copy at all the tool answers «non disponibile»
without blocking anything else.

The week runs Sunday to Saturday in New York (the file's own week).
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from smtrading.datasources.base import (
    DataSource,
    SourceError,
    cache_read,
    cache_write,
    log,
    register,
)
from smtrading.storico import dati as storico_dati

URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
USER_AGENT = "SMTrading research bot (contact via project)"
REFRESH_S = 3600
KEEP_S = 8 * 86400
CACHE_KEY = "ds:forexfactory:week"
GATE_KEY = "ds:forexfactory:gate"
NEW_YORK = ZoneInfo("America/New_York")
ROME = ZoneInfo("Europe/Rome")

IMPORTANCE = {"Low": "low", "Medium": "medium", "High": "high", "Holiday": "holiday",
              "Non-Economic": "none"}
LEVELS = ("low", "medium", "high")


def _text(v: Any) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def _iso_z(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_week(raw: Any) -> list[dict]:
    """The events of the file, normalised and sorted by time; malformed rows are skipped."""
    if not isinstance(raw, list):
        raise SourceError("ForexFactory ha risposto in un formato inatteso (non un elenco)")
    out = []
    for row in raw:
        if not isinstance(row, dict) or not _text(row.get("title")):
            continue
        try:
            ts = datetime.fromisoformat(str(row.get("date")))
        except ValueError:
            continue
        if ts.tzinfo is None:
            continue
        out.append({"title": row["title"].strip(), "currency": _text(row.get("country")) or "",
                    "time_utc": _iso_z(ts),
                    "importance": IMPORTANCE.get(str(row.get("impact")), "none"),
                    "forecast": _text(row.get("forecast")),
                    "previous": _text(row.get("previous"))})
    out.sort(key=lambda e: e["time_utc"])
    return out


def current_week(now: datetime) -> tuple[date, date]:
    """(Sunday, Saturday) of the week of `now`, New York dates: the file's week."""
    day = now.astimezone(NEW_YORK).date()
    sunday = day - timedelta(days=(day.weekday() + 1) % 7)
    return sunday, sunday + timedelta(days=6)


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s)


def filter_events(events: list[dict], *, currencies: set[str] | None = None,
                  min_importance: str = "low", start: date | None = None,
                  end: date | None = None) -> list[dict]:
    """The events of the filters, each with `time_rome` (dates compared in Rome time).
    `min_importance` low keeps every event (holidays included); medium/high only those."""
    floor = LEVELS.index(min_importance)
    out = []
    for e in events:
        if currencies and e["currency"].upper() not in currencies:
            continue
        level = e["importance"]
        if floor > 0 and (level not in LEVELS or LEVELS.index(level) < floor):
            continue
        rome = _utc(e["time_utc"]).astimezone(ROME)
        if (start and rome.date() < start) or (end and rome.date() > end):
            continue
        out.append({**e, "time_rome": rome.strftime("%Y-%m-%dT%H:%M:%S%z")})
    return out


@register
class ForexFactory(DataSource):
    name = "forexfactory"
    label = "ForexFactory"
    description = "Calendario economico della settimana (file pubblico, letto al massimo una volta l'ora)"
    capabilities = frozenset({"calendario economico"})
    default_rate_limit_per_min = 1

    # per process: the last read attempt (monotonic-free: wall clock of the call) and copy
    _last_attempt: ClassVar[datetime | None] = None
    _memory: ClassVar[dict | None] = None

    @classmethod
    def reset_process_state(cls) -> None:
        cls._last_attempt = None
        cls._memory = None

    def headers(self) -> dict[str, str]:
        return {"User-Agent": USER_AGENT, "Accept": "application/json"}

    async def _gate(self, now: datetime) -> bool:
        """True when this call may read the file (once an hour, every process)."""
        cls = type(self)
        if cls._last_attempt is not None and now - cls._last_attempt < timedelta(seconds=REFRESH_S):
            return False
        if self.redis is not None:
            try:
                if not await self.redis.set(GATE_KEY, now.isoformat(), nx=True, ex=REFRESH_S):
                    return False
            except Exception:  # noqa: BLE001 - logged; the process limit still holds
                log.warning("forexfactory: Redis gate unreadable, process limit only",
                            exc_info=True)
        cls._last_attempt = now
        return True

    async def week(self, now: datetime | None = None) -> dict:
        """{fetched_at, stale, events}: the copy when under an hour old, else a new read
        (when the gate allows it), else the last copy marked stale. The events go to the
        «storico dei dati» (`storico.dati`, never raises)."""
        out = await self._week(now)
        storico_dati.keep_events(lambda: storico_dati.forexfactory_rows(out.get("events") or []))
        return out

    async def _week(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(UTC)
        cls = type(self)
        copy = await cache_read(self.redis, CACHE_KEY) or cls._memory
        if copy and now - datetime.fromisoformat(copy["fetched_at"]) < timedelta(seconds=REFRESH_S):
            return {**copy, "stale": False}
        if await self._gate(now):
            try:
                events = parse_week(await self._json(URL))
            except SourceError as e:
                if self.outcome is None or self.outcome[0]:
                    self.outcome = (False, str(e))
                if copy:
                    return {**copy, "stale": True}
                raise SourceError(f"Calendario economico non disponibile: {e}") from None
            copy = {"fetched_at": now.isoformat(), "events": events}
            cls._memory = copy
            await cache_write(self.redis, CACHE_KEY, copy, KEEP_S)
            return {**copy, "stale": False}
        if copy:
            return {**copy, "stale": True}
        raise SourceError("Calendario economico non disponibile: l'ultima lettura non è "
                          "riuscita e il file si legge al massimo una volta l'ora")

    async def health_check(self) -> None:
        await self.week()
