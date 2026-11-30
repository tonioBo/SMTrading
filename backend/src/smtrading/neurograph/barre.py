"""The nightly minute bars for Neurograph («barre1m»): the 1-minute bars of the Nasdaq-100 equities of the catalog
(indices contain NDX), one file per US trading day, from SMTrading's own market-data router (Alpaca). With the Alpaca provider config "historical_feed": "sip" the bars
are the full consolidated feed (free for history); without it the IEX feed (the minutes without an IEX trade are missing).

Neurograph uses them to test the automatic rules on US equities with Alpaca's own prices (its tests on crypto, T0-r6
and T0-r7, found no edge; on US equities the cost is only the spread). Same contract as the nightly export
(sender.py): POST {SMT_NEUROGRAPH_EXPORT_URL}/barre1m/{AAAA-MM-GG}, Bearer key, X-SMT-Export-Id (version VERSION), X-SMT-Rows,
JSON Lines; one row per bar: {"simbolo", "t" (ISO UTC, the bar's start), "o", "h", "l", "c", "v"} (decimal strings).

`run_barre` runs from the worker every CHECK_S, only in the Rome night window [NIGHT_FROM, NIGHT_TO) so the requests do
not compete with the trading day; each pass sends at most DAYS_PER_PASS days, oldest first, from FIRST_DAY to the
last US weekday before today (Rome). A day is marked done in `job_runs` (JOB, the day) only after Neurograph
confirmed it (200/201); a failed day is tried again at the next pass. A day with too many failed symbols
(more than MAX_FAILED_SHARE) is not sent. No key = off. Nothing here places or changes an order.
"""

import logging
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import any_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.logsetup import register_secret
from smtrading.common.money import decimal_to_str
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.jobs.runs import job_done, run_job_once
from smtrading.marketdata.types import Timeframe
from smtrading.neurograph.sender import CONFIRMED, MAX_BODY, _key, _post, body_of

log = logging.getLogger("smtrading.neurograph")

JOB = "neurograph barre1m v2"  # v2: back to 2016 with the full SIP feed (v1: IEX from 3/8/2026)
VERSION = 2  # Neurograph replaces a day it already holds with a higher version (the v1 days come again)
KIND = "barre1m"
INDEX = "NDX"
FIRST_DAY = date(2016, 1, 4)  # Alpaca's history starts in 2016 (about 2,700 days: two weeks of nights)
NIGHT_FROM, NIGHT_TO = time(1, 0), time(7, 0)  # Rome
DAYS_PER_PASS = 3
MAX_FAILED_SHARE = 0.2
CHECK_S = 300
ROME = ZoneInfo("Europe/Rome")


async def symbols(session: AsyncSession) -> list[str]:
    rows = (await session.scalars(
        select(Instrument.symbol).where(Instrument.asset_class == AssetClass.us_equity, Instrument.active.is_(True),
                                        INDEX == any_(Instrument.indices)).order_by(Instrument.symbol))).all()
    return list(rows)


def pending(today: date) -> list[date]:
    """The US weekdays from FIRST_DAY to the day before `today` (holidays give empty files)."""
    days, d = [], FIRST_DAY
    while d < today:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


async def build_bars(router, syms: list[str], day: date) -> tuple[list[dict], int]:
    """The rows of `day` (UTC day) for every symbol, and how many symbols failed."""
    start = datetime.combine(day, time(0), tzinfo=UTC)
    end = start + timedelta(days=1)
    rows, failed = [], 0
    for s in syms:
        try:
            bars = await router.get_bars(s, Timeframe.m1, start, end)
        except Exception as e:  # noqa: BLE001  one symbol does not stop the day
            failed += 1
            log.warning("barre1m %s %s: %s", s, day, type(e).__name__)
            continue
        for b in bars:
            if start <= b.ts < end:
                rows.append({"simbolo": s, "t": b.ts.isoformat(), "o": decimal_to_str(b.open), "h": decimal_to_str(b.high),
                             "l": decimal_to_str(b.low), "c": decimal_to_str(b.close), "v": decimal_to_str(b.volume)})
    rows.sort(key=lambda r: (r["t"], r["simbolo"]))
    return rows, failed


async def run_barre(now: datetime, *, sessionmaker: async_sessionmaker[AsyncSession], http: httpx.AsyncClient,
                    router, settings=None) -> dict | None:
    """One pass: None outside the night window or without a key, else what was sent."""
    settings = settings or get_settings()
    key = _key(settings)
    local = now.astimezone(ROME)
    if key is None or not settings.neurograph_export_url or not NIGHT_FROM <= local.time() < NIGHT_TO:
        return None
    register_secret(key)
    async with sessionmaker() as session:
        syms = await symbols(session)
        todo = [d for d in pending(local.date()) if not await job_done(session, JOB, d.isoformat())][:DAYS_PER_PASS]
    out = {"sent": [], "failed": []}
    if not syms:
        return out
    for day in todo:
        rows, failed = await build_bars(router, syms, day)
        if failed > MAX_FAILED_SHARE * len(syms):
            out["failed"].append({"day": day.isoformat(), "reason": f"{failed} of {len(syms)} symbols failed"})
            continue
        body = body_of(rows)
        if len(body) > MAX_BODY:
            out["failed"].append({"day": day.isoformat(), "reason": "file over 64 MB"})
            continue
        r = await _post(http, settings.neurograph_export_url, key, KIND, day, VERSION, body, len(rows))
        if r.status != CONFIRMED:
            out["failed"].append({"day": day.isoformat(), "reason": f"{r.status} {r.http_status}: {r.message}"})
            if r.stop:
                break
            continue
        async with sessionmaker() as session:
            await run_job_once(session, JOB, day.isoformat())
            await session.commit()
        out["sent"].append({"day": day.isoformat(), "rows": len(rows), "failed_symbols": failed})
        log.info("barre1m %s: %s rows sent (%s symbols failed)", day, len(rows), failed)
    return out


class NeurographBarsJob:
    def __init__(self, sessionmaker, http, router, *, clock=lambda: datetime.now(UTC), check_s: float = CHECK_S) -> None:
        self._sm, self._http, self._router, self._clock, self._check_s = sessionmaker, http, router, clock, check_s

    async def tick(self) -> dict | None:
        try:
            return await run_barre(self._clock(), sessionmaker=self._sm, http=self._http, router=self._router)
        except Exception:
            log.exception("neurograph barre1m failed")
            return None

    async def run(self) -> None:
        import asyncio

        from smtrading.worker.jobstate import job_tick
        while True:
            await self.tick()
            await job_tick()
            await asyncio.sleep(self._check_s)
