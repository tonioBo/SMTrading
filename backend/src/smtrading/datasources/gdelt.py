"""GDELT DOC 2.0 (`get_news_world`), no key: world news about a company, a country or a
keyword, with the tone of the coverage.

`https://api.gdeltproject.org/api/v2/doc/doc?query=…&format=json&timespan=<n>d`, two modes:
`artlist` (the articles, newest first: url, title, seendate `YYYYMMDDTHHMMSSZ`, domain,
language, sourcecountry; `{}` when nothing matches) and `timelinetone` (the average tone of
the matching coverage, one point every 15 minutes to an hour; below 0 = negative coverage,
typically between -10 and +10). A query GDELT refuses answers 200 with a plain text.

Terms: **at most one request every 5 seconds** (more answers 429): `MIN_INTERVAL_S` between
requests in each process and a Redis gate shared by the processes (`GATE_KEY`, waiting up to
`MAX_WAIT_S`), plus the connector's per-minute limit; every search cached `CACHE_TTL_S`.
GDELT is cited in every answer (`ATTRIBUTION`).
"""

import asyncio
import hashlib
import time
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, ClassVar

from smtrading.datasources.base import DataSource, SourceError, cache_json, log, register

URL = "https://api.gdeltproject.org/api/v2/doc/doc"
ATTRIBUTION = "Source: The GDELT Project (https://www.gdeltproject.org/)."
MIN_INTERVAL_S = 6.0  # GDELT asks one request every 5 seconds at most
MAX_WAIT_S = 20.0
GATE_KEY = "ds:gdelt:gate"
CACHE_TTL_S = 900
BUSY = "GDELT: troppe richieste (al massimo una ogni 5 secondi), riprova tra un minuto"


def _ts(v: Any) -> str | None:
    try:
        return datetime.strptime(str(v), "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def _2(v: float) -> str:
    return format(Decimal(str(v)).quantize(Decimal("0.01"), ROUND_HALF_UP), "f")


def parse_articles(raw: Any, limit: int) -> list[dict]:
    if not isinstance(raw, dict):
        raise ValueError("not an object")  # noqa: TRY004 - a bad answer, like a bad value
    out = []
    for a in raw.get("articles") or []:
        if not isinstance(a, dict) or not a.get("url"):
            continue
        out.append({"title": str(a.get("title") or "").strip(), "url": a["url"],
                    "domain": a.get("domain"), "language": a.get("language"),
                    "country": a.get("sourcecountry"), "seen_at": _ts(a.get("seendate"))})
    return out[:limit]


def parse_tone(raw: Any) -> dict | None:
    """{average, low, high, latest, latest_at, points} of the timeline; None when empty."""
    if not isinstance(raw, dict):
        raise ValueError("not an object")  # noqa: TRY004 - a bad answer, like a bad value
    pts = []
    for series in raw.get("timeline") or []:
        for p in (series or {}).get("data") or []:
            try:
                pts.append((str(p["date"]), float(p["value"])))
            except (KeyError, TypeError, ValueError):
                continue
    if not pts:
        return None
    pts.sort()
    values = [v for _, v in pts]
    return {"average": _2(sum(values) / len(values)), "low": _2(min(values)),
            "high": _2(max(values)), "latest": _2(values[-1]), "latest_at": _ts(pts[-1][0]),
            "points": len(pts)}


@register
class Gdelt(DataSource):
    name = "gdelt"
    label = "GDELT"
    description = ("Notizie di tutto il mondo con il tono della copertura (GDELT): una ricerca "
                   "ogni 5 secondi al massimo, in cache")
    capabilities = frozenset({"notizie mondiali con tono"})
    default_rate_limit_per_min = 8
    attribution = ATTRIBUTION

    _next_slot: ClassVar[float] = 0.0

    @classmethod
    def reset_process_state(cls) -> None:
        cls._next_slot = 0.0

    async def _pace(self) -> None:
        cls = type(self)
        now = time.monotonic()
        slot = max(now, cls._next_slot)
        cls._next_slot = slot + MIN_INTERVAL_S  # reserved before awaiting: no lock needed
        if slot > now:
            await asyncio.sleep(slot - now)
        if self.redis is None:
            return
        deadline = time.monotonic() + MAX_WAIT_S
        while True:
            try:
                if await self.redis.set(GATE_KEY, "1", nx=True,
                                        px=max(1, int(MIN_INTERVAL_S * 1000))):
                    return
            except Exception:  # noqa: BLE001 - logged; the process spacing still holds
                log.warning("gdelt: Redis gate unreadable, process spacing only", exc_info=True)
                return
            if time.monotonic() >= deadline:
                self.outcome = (False, "occupato")
                raise SourceError(BUSY)
            await asyncio.sleep(min(0.5, MIN_INTERVAL_S))

    async def _doc(self, params: dict) -> Any:
        r = await self._get(URL, params={**params, "format": "json"}, allow=(429,))
        if r.status_code == 429:
            self.outcome = (False, "HTTP 429")
            raise SourceError(BUSY)
        try:
            return r.json()
        except ValueError:
            # a query GDELT refuses (too short, a bad operator): a plain text, never shown
            self.outcome = (True, None)
            raise SourceError("GDELT ha rifiutato la ricerca: usa parole di almeno tre "
                              "lettere, nomi tra virgolette per le frasi") from None

    async def _search(self, query: str, days: int, limit: int) -> dict:
        base = {"query": query, "timespan": f"{days}d"}
        try:
            articles = parse_articles(
                await self._doc({**base, "mode": "artlist", "maxrecords": limit,
                                 "sort": "datedesc"}), limit)
        except ValueError:
            raise self.unexpected("articoli") from None
        out: dict[str, Any] = {"articles": articles, "tone": None}
        if not articles:
            return out
        try:
            out["tone"] = parse_tone(await self._doc({**base, "mode": "timelinetone"}))
        except (SourceError, ValueError) as e:
            # the articles arrived: the source works, the tone is just missing this time
            out["tone_error"] = str(e) if isinstance(e, SourceError) else "tono non leggibile"
            self.outcome = (True, None)
        return out

    async def search(self, query: str, days: int, limit: int,
                     language: str | None = None) -> dict:
        q = f"{query} sourcelang:{language}" if language else query
        key = "ds:gdelt:" + hashlib.sha256(f"{q}|{days}|{limit}".encode()).hexdigest()[:32]

        async def load() -> dict:
            return await self._search(q, days, limit)

        return await cache_json(self.redis, key, CACHE_TTL_S, load)

    async def health_check(self) -> None:
        await self._doc({"query": "economy", "timespan": "1d", "mode": "artlist",
                         "maxrecords": 1})
