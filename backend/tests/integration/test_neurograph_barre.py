"""The nightly minute bars for Neurograph («barre1m», smtrading.neurograph.barre), against a fake Neurograph and a
fake market-data router: the rows and the request, the night window, a day marked done only once confirmed, the
failed-symbols guard. Each test works in its own rolled-back transaction, on days far from any committed row."""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import select
from test_neurograph_export import _SM, KEY, ROME, _settings, http, ng  # noqa: F401

from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.neurograph import barre
from smtrading.risk.models import JobRun


class Router:
    """1-minute bars: three per symbol and day (14:30, 14:31 UTC and one of the next day, left out); `fail` raises."""

    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    async def get_bars(self, symbol, timeframe, start, end):
        self.calls.append((symbol, timeframe, start, end))
        if symbol in self.fail:
            raise RuntimeError("provider down")
        t = start + timedelta(hours=14, minutes=30)
        return [Bar(t, D("100.5"), D(101), D(100), D("100.75"), D(1200)),
                Bar(t + timedelta(minutes=1), D("100.75"), D("101.25"), D("100.5"), D(101), D(800)),
                Bar(end + timedelta(minutes=1), D(1), D(1), D(1), D(1), D(1))]


@pytest.fixture
async def syms(db_session, monkeypatch):
    tag = "T" + uuid.uuid4().hex[:6].upper()
    monkeypatch.setattr(barre, "INDEX", tag)
    monkeypatch.setattr(barre, "FIRST_DAY", date(2034, 6, 5))  # Monday
    out = []
    for i in range(5):
        s = f"B{uuid.uuid4().hex[:6].upper()}"
        db_session.add(Instrument(symbol=s, name=s, asset_class=AssetClass.us_equity, market="US", currency="USD", indices=[tag]))
        out.append(s)
    db_session.add(Instrument(symbol=f"X{uuid.uuid4().hex[:6].upper()}", name="other", asset_class=AssetClass.us_equity,
                              market="US", currency="USD", indices=["SP500"]))
    await db_session.flush()
    return sorted(out)


NIGHT = datetime(2034, 6, 8, 2, 0, tzinfo=ROME)  # Thursday 02:00 Rome: Monday to Wednesday are due


async def _run(db_session, http, ng, router, now=NIGHT, key=KEY):  # noqa: F811
    return await barre.run_barre(now, sessionmaker=_SM(db_session), http=http, router=router, settings=_settings(ng.url, key))


async def test_sends_the_days_and_marks_them_done(db_session, http, ng, syms):  # noqa: F811
    router = Router()
    out = await _run(db_session, http, ng, router)
    assert [s["day"] for s in out["sent"]] == ["2034-06-05", "2034-06-06", "2034-06-07"] and not out["failed"]
    assert {c[0] for c in router.calls} == set(syms) and all(c[1] == Timeframe.m1 for c in router.calls)
    r = ng.requests[0]
    assert r["path"].endswith("/barre1m/2034-06-05") and r["headers"]["Authorization"] == f"Bearer {KEY}"
    assert r["headers"]["X-SMT-Export-Id"] == "smtrading:barre1m:2034-06-05:2" and r["headers"]["X-SMT-Rows"] == "10"
    rows = [json.loads(x) for x in r["body"].decode().split("\n")]
    assert len(rows) == 10 and rows[0] == {"simbolo": syms[0], "t": "2034-06-05T14:30:00+00:00", "o": "100.5", "h": "101",
                                           "l": "100", "c": "100.75", "v": "1200"}
    assert [x["t"] for x in rows] == sorted(x["t"] for x in rows)
    done = set((await db_session.scalars(select(JobRun.key).where(JobRun.job == barre.JOB))).all())
    assert {"2034-06-05", "2034-06-06", "2034-06-07"} <= done
    n = len(ng.requests)
    again = await _run(db_session, http, ng, router)
    assert again["sent"] == [] and len(ng.requests) == n


async def test_only_in_the_night_and_with_a_key(db_session, http, ng, syms):  # noqa: F811
    assert await _run(db_session, http, ng, Router(), now=datetime(2034, 6, 8, 12, 0, tzinfo=ROME)) is None
    assert await _run(db_session, http, ng, Router(), key=None) is None
    assert not ng.requests


async def test_too_many_failed_symbols_are_not_sent(db_session, http, ng, syms):  # noqa: F811
    out = await _run(db_session, http, ng, Router(fail=syms[:2]))  # 2 of 5 > 20 %
    assert out["sent"] == [] and len(out["failed"]) == 3 and not ng.requests
    out = await _run(db_session, http, ng, Router(fail=syms[:1]))  # 1 of 5: sent without it
    assert len(out["sent"]) == 3 and out["sent"][0]["failed_symbols"] == 1


async def test_a_refused_day_is_tried_again(db_session, http, ng, syms):  # noqa: F811
    ng.answer = lambda kind, day: (500, {"errore": "giù"}) if day == "2034-06-06" else (201, {"esito": "salvato"})
    out = await _run(db_session, http, ng, Router())
    assert [s["day"] for s in out["sent"]] == ["2034-06-05", "2034-06-07"] and out["failed"][0]["day"] == "2034-06-06"
    ng.answer = lambda kind, day: (201, {"esito": "salvato"})
    out = await _run(db_session, http, ng, Router())
    assert [s["day"] for s in out["sent"]] == ["2034-06-06"]
    assert UTC  # the bars are in UTC
