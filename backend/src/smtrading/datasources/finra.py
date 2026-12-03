"""FINRA Reg SHO daily short sale volume (`get_sentiment`), no key: US symbols only.

One public file per trading day, `CNMSshvol<YYYYMMDD>.txt` (the consolidated NMS file),
pipe separated: `Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market`, volumes
with decimals (fractional shares). The file appears after the US close; a day without a
file (not yet published, a holiday) answers 403 and is an answer, not a failure.

Each day file (about 12,000 symbols, 0.5 MB) is read once and kept in Redis as a compact
{symbol: [short, exempt, total]} for `DAY_TTL_S`; a missing day is remembered for
`MISSING_RECENT_TTL_S` when recent (it may still come), a day otherwise.

Short volume is the volume of the day's sales marked short (market makers included), not
the short interest. Terms: FINRA data for non-commercial use (`TERMS`, in every answer).
"""

from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from smtrading.datasources.base import (
    CONCURRENCY,
    DataSource,
    cache_read,
    cache_write,
    first_error,
    gather_limited,
    register,
)

BASE_URL = "https://cdn.finra.org/equity/regsho/daily/"
URL = BASE_URL + "CNMSshvol{day}.txt"
TERMS = ("Source: FINRA Reg SHO daily short sale volume (consolidated NMS file); FINRA data, "
         "non-commercial use.")
HEADER = ["Date", "Symbol", "ShortVolume", "ShortExemptVolume", "TotalVolume"]
NEW_YORK = ZoneInfo("America/New_York")
DAY_TTL_S = 4 * 86400
MISSING_RECENT_TTL_S = 1800
MISSING_OLD_TTL_S = 86400
EXTRA_PROBES = 6  # weekdays tried beyond the days asked (holidays, today not out yet)
MAX_DAYS = 10


def finra_symbol(symbol: str) -> str | None:
    """The FINRA symbol of a US listing (share class BRK.B / BRK-B -> BRK/B); None for a
    market suffix (ENI.MI), a crypto or forex pair."""
    s = (symbol or "").strip().upper()
    if not s or any(c in s for c in "=:/^ ") or s.endswith("-USD"):
        return None
    for sep in (".", "-"):
        head, found, tail = s.partition(sep)
        if found:
            if len(tail) != 1 or not head.isalnum():
                return None
            return f"{head}/{tail}"
    return s if s.isalnum() and len(s) <= 10 else None


def parse_day(text: str) -> dict[str, list[str]]:
    """{SYMBOL: [short, exempt, total]} of a day file; ValueError when it is not one."""
    lines = text.splitlines()
    if not lines or lines[0].split("|")[:5] != HEADER:
        raise ValueError("not a FINRA short volume file")
    out: dict[str, list[str]] = {}
    for line in lines[1:]:
        parts = line.split("|")
        if len(parts) < 5 or not parts[1]:
            continue
        out[parts[1]] = parts[2:5]
    return out


def _whole(v: str) -> Decimal:
    return Decimal(v).quantize(Decimal(1), ROUND_HALF_UP)


def _ratio(short: Decimal, total: Decimal) -> Decimal | None:
    return (short / total).quantize(Decimal("0.001"), ROUND_HALF_UP) if total > 0 else None


def weekdays_back(today: date, n: int) -> list[date]:
    out, d = [], today
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


@register
class Finra(DataSource):
    name = "finra"
    label = "FINRA"
    description = ("Volume giornaliero delle vendite allo scoperto dei titoli USA (FINRA Reg "
                   "SHO), pubblicato dopo la chiusura americana; uso non commerciale")
    capabilities = frozenset({"vendite allo scoperto USA"})
    default_rate_limit_per_min = 20

    async def _day(self, day: date, today: date) -> dict[str, list[str]] | None:
        """The day's map, None when the file is not there (403/404)."""
        key = f"ds:finra:day:{day:%Y%m%d}"
        hit = await cache_read(self.redis, key)
        if hit is not None:
            return hit or None  # {} = known missing
        r = await self._get(URL.format(day=f"{day:%Y%m%d}"), allow=(403, 404))
        if r.status_code in (403, 404):
            recent = (today - day).days <= 3
            await cache_write(self.redis, key, {},
                              MISSING_RECENT_TTL_S if recent else MISSING_OLD_TTL_S)
            return None
        try:
            rows = parse_day(r.text)
        except ValueError:
            raise self.unexpected("file del giorno") from None
        await cache_write(self.redis, key, rows, DAY_TTL_S)
        return rows

    async def short_volume(self, symbol: str, days: int, now: datetime | None = None) -> dict:
        """The last `days` published days of `symbol` (FINRA form), newest first.
        LookupError when no published day lists it."""
        sym = finra_symbol(symbol)
        if sym is None:
            raise LookupError(symbol)
        today = (now or datetime.now(UTC)).astimezone(NEW_YORK).date()
        found: list[dict] = []
        published = 0
        candidates = weekdays_back(today, days + EXTRA_PROBES)
        fetched: list[tuple[date, dict | None]] = []
        # the days read a few together, newest first, never more than still needed
        while candidates and sum(r is not None for _, r in fetched) < days:
            n = min(CONCURRENCY, days - sum(r is not None for _, r in fetched))
            batch, candidates = candidates[:n], candidates[n:]
            results = await gather_limited(batch, lambda d: self._day(d, today))
            first_error(results)
            fetched += list(zip(batch, results, strict=True))
        for day, rows in fetched:
            if published >= days:
                break
            if rows is None:
                continue
            published += 1
            row = rows.get(sym)
            if row is None:
                continue
            try:
                short, _, total = (Decimal(x) for x in row)
            except (InvalidOperation, TypeError):
                continue
            ratio = _ratio(short, total)
            found.append({"date": day.isoformat(), "short_volume": str(_whole(row[0])),
                          "short_exempt_volume": str(_whole(row[1])),
                          "total_volume": str(_whole(row[2])),
                          "short_ratio": str(ratio) if ratio is not None else None})
        if not found:
            raise LookupError(sym)
        ratios = [Decimal(d["short_ratio"]) for d in found if d["short_ratio"] is not None]
        avg = (sum(ratios) / len(ratios)).quantize(Decimal("0.001")) if ratios else None
        return {"symbol": sym, "days": found,
                "average_short_ratio": str(avg) if avg is not None else None}

    async def health_check(self) -> None:
        today = datetime.now(UTC).astimezone(NEW_YORK).date()
        for day in weekdays_back(today, 1 + EXTRA_PROBES):
            if await self._day(day, today) is not None:
                return
        raise self.unexpected("nessun file recente")
