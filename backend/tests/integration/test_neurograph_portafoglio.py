"""The nightly portfolio file for Sestante (smtrading.neurograph.portafoglio), against a fake Sestante. Each test works
in its own rolled-back transaction, on days far from any committed row."""
# ruff: noqa: F811

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest
from test_neurograph_export import _SM, IN_DAY, KEY, ROME, _fill, _order, _settings, http, ng, world  # noqa: F401

from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.neurograph import portafoglio as pf
from smtrading.paperclip.models import AgentCostDay
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.risk.models import EquitySnapshot, SnapshotKind

DAY = date(2034, 6, 10)
NIGHT = datetime(2034, 6, 11, 2, 0, tzinfo=ROME)  # the night after DAY


@pytest.fixture(autouse=True)
def _first(monkeypatch):
    monkeypatch.setattr(pf, "FIRST_DAY", date(2034, 6, 9))


async def _snap(db_session, p, at, equity):
    db_session.add(EquitySnapshot(portfolio_id=p.id, ts=at, kind=SnapshotKind.periodic, equity_eur=D(equity),
                                  cash_eur=D(40), exposure_eur=D(60), margin_used_eur=D(0)))
    await db_session.flush()


def _rows(rows, kind, *portfolios):
    codes = {p.code or p.name for p in portfolios}
    return [r for r in rows if r["riga"] == kind and (kind == "costo" or r["portafoglio"] in codes)]


class Router:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    async def get_bars(self, symbol, timeframe, start, end):
        self.calls.append((symbol, timeframe, start, end))
        if self.fail:
            raise RuntimeError("provider down")
        return [Bar(start + timedelta(minutes=i), D("1.5"), D(2), D(1), D("1.25"), D(10)) for i in (-1, 0, 8, 9)]


async def _run(db_session, http, ng, now=NIGHT, key=KEY, router=None):
    return await pf.run_portafoglio(now, sessionmaker=_SM(db_session), http=http, router=router or Router(), settings=_settings(ng.url, key))


async def test_values_are_the_last_snapshot_of_the_rome_day(db_session, world):
    w = world
    twin = Portfolio(name=f"T-{uuid.uuid4().hex[:8]}", in_totals=False, neurograph_export=True, twin_of_id=w.camp.id)
    db_session.add(twin)
    await db_session.flush()
    end = datetime(2034, 6, 10, 22, 0, tzinfo=UTC)  # midnight of Rome, summer time
    await _snap(db_session, w.camp, end - timedelta(hours=3), "100.5")
    await _snap(db_session, w.camp, end - timedelta(minutes=5), "101.25")
    await _snap(db_session, w.camp, end, "999")  # the day after
    await _snap(db_session, twin, end - timedelta(minutes=5), "99")
    for p in (w.hidden, w.archived):
        await _snap(db_session, p, end - timedelta(minutes=5), "1")
    await _snap(db_session, w.flagged, end - timedelta(days=1, minutes=5), "7")  # the day before: no row
    rows = _rows(await pf.build_rows(db_session, DAY, NIGHT), "valore", w.camp, twin, w.hidden, w.archived, w.flagged)
    assert sorted(rows, key=lambda r: r["ambito"]) == [
        {"riga": "valore", "schema": 1, "ambito": "campagna", "gemello_di": None, "portafoglio": w.camp.code,
         "giorno": "2034-06-10", "ts": "2034-06-10T21:55:00+00:00", "valore_eur": "101.25", "liquidita_eur": "40",
         "esposizione_eur": "60", "versamenti": {}},
        {"riga": "valore", "schema": 1, "ambito": "gemello_senza_agenti", "gemello_di": w.camp.code, "portafoglio": twin.name,
         "giorno": "2034-06-10", "ts": "2034-06-10T21:55:00+00:00", "valore_eur": "99", "liquidita_eur": "40",
         "esposizione_eur": "60", "versamenti": {}}]


async def test_the_real_money_portfolio_rows_say_reale(db_session, world):
    """S1: the portfolio file tags a real-money portfolio (REA, RIT) «reale» like the other files."""
    from smtrading.brokers.models import BrokerLink
    live = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="etoro_live")
    db_session.add(live)
    await db_session.flush()
    real = Portfolio(name=f"R-{uuid.uuid4().hex[:8]}", in_totals=False, neurograph_export=True,
                     broker_link_id=live.id)
    db_session.add(real)
    await db_session.flush()
    end = datetime(2034, 6, 10, 22, 0, tzinfo=UTC)
    await _snap(db_session, real, end - timedelta(minutes=5), "50")
    await _snap(db_session, world.flagged, end - timedelta(minutes=5), "7")
    rows = _rows(await pf.build_rows(db_session, DAY, NIGHT), "valore", real, world.flagged)
    assert {r["portafoglio"]: r["ambito"] for r in rows} == {real.name: "reale", world.flagged.name: "prova_intraday"}


async def test_deposits_are_told_apart_from_gains(db_session, world):
    w = world
    cash = await get_or_create_account(db_session, portfolio_id=w.camp.id, asset="EUR", kind=AccountKind.cash)
    ext = await get_or_create_account(db_session, portfolio_id=None, asset="EUR", kind=AccountKind.system_equity)
    for kind, amount in ((JournalType.DEPOSIT, 500), (JournalType.WITHDRAWAL, -120), (JournalType.TRADE, -30)):
        await post_journal(db_session, type=kind, lines=[LineSpec(cash.id, D(amount)), LineSpec(ext.id, D(-amount))],
                           author_type="system", author_id=None)
    now = datetime.now(UTC)  # the journals are written now
    start, end = now - timedelta(hours=1), now + timedelta(hours=1)
    assert await pf._flows(db_session, [w.camp.id], start, end) == {w.camp.id: {"EUR": "380"}}
    assert await pf._flows(db_session, [w.camp.id], start - timedelta(days=1), start) == {}


async def test_costs_carry_the_last_week(db_session, world):
    agent = f"a-{uuid.uuid4().hex[:8]}"
    for d in (DAY - timedelta(days=7), DAY - timedelta(days=6), DAY, DAY + timedelta(days=1)):
        db_session.add(AgentCostDay(day=d, paperclip_agent_id=agent, paperclip_agent_name="PM", api_usd=D("1.5"),
                                    subscription_usd=D(0), other_usd=D(0), runs=3))
    await db_session.flush()
    rows = [r for r in await pf.build_rows(db_session, DAY, NIGHT) if r["riga"] == "costo" and r["agente_id"] == agent]
    assert [r["giorno"] for r in rows] == ["2034-06-04", "2034-06-10"]
    assert (rows[0]["api_usd"], rows[0]["corse"], rows[0]["agente"]) == ("1.5", 3, "PM")


async def test_positions_only_in_yesterdays_file(db_session, world):
    w = world
    for p, qty in ((w.camp, 3), (w.hidden, 5), (w.flagged, 0)):
        db_session.add(Position(portfolio_id=p.id, symbol=w.sym, qty=D(qty), avg_price=D("101.5")))
    await db_session.flush()
    rows = _rows(await pf.build_rows(db_session, DAY, NIGHT), "posizione", w.camp, w.hidden, w.flagged)
    assert [(r["portafoglio"], r["simbolo"], r["quantita"], r["prezzo_medio"], r["classe"], r["valuta"]) for r in rows] == [
        (w.camp.code, w.sym, "3", "101.5", "us_equity", "USD")]
    assert rows[0]["rilevata"] == "2034-06-11T00:00:00+00:00"
    assert not _rows(await pf.build_rows(db_session, DAY - timedelta(days=1), NIGHT), "posizione", w.camp)


async def test_sends_every_day_once_the_newest_first(db_session, http, ng, world):
    out = await _run(db_session, http, ng)
    assert [s["day"] for s in out["sent"]] == ["2034-06-10", "2034-06-09"] and not out["failed"]
    r = ng.requests[0]
    assert r["path"].endswith("/portafoglio/2034-06-10") and r["headers"]["Authorization"] == f"Bearer {KEY}"
    assert r["headers"]["X-SMT-Export-Id"] == "smtrading:portafoglio:2034-06-10:1"
    rows = [json.loads(x) for x in r["body"].decode().split("\n") if x]
    assert int(r["headers"]["X-SMT-Rows"]) == len(rows)
    assert (await _run(db_session, http, ng))["sent"] == [] and len(ng.requests) == 2


async def test_only_in_the_window_and_with_a_key(db_session, http, ng, world):
    assert await _run(db_session, http, ng, now=datetime(2034, 6, 11, 0, 59, tzinfo=ROME)) is None
    assert await _run(db_session, http, ng, now=datetime(2034, 6, 11, 12, 0, tzinfo=ROME)) is None
    assert await _run(db_session, http, ng, key=None) is None
    assert not ng.requests


async def test_a_refused_file_stops_the_pass_and_is_tried_again(db_session, http, ng, world):
    ng.answer = lambda kind, day: (404, {})
    out = await _run(db_session, http, ng)
    assert out["sent"] == [] and len(out["failed"]) == 1 and len(ng.requests) == 1
    ng.answer = lambda kind, day: (201, {"esito": "salvato"})
    assert len((await _run(db_session, http, ng))["sent"]) == 2


async def test_the_rows_carry_no_key_and_no_telegram_text(db_session, http, ng, world):
    await _run(db_session, http, ng)
    assert all(KEY.encode() not in r["body"] for r in ng.requests)


def test_the_job_has_a_pass_interval_behind_the_gate():
    from smtrading.admin.system_health import GATED_JOBS, JOB_INTERVALS
    assert JOB_INTERVALS[pf.JOB] == pf.CHECK_S and pf.JOB in GATED_JOBS


async def test_the_bars_around_a_brokers_fill(db_session, http, ng, world):
    w = world
    o = await _order(db_session, w, w.camp, broker_sent_at=IN_DAY + timedelta(seconds=2))
    f = await _fill(db_session, o, at=IN_DAY + timedelta(hours=1))
    sim = await _fill(db_session, await _order(db_session, w, w.camp))
    sim.source = "sim"
    await _fill(db_session, await _order(db_session, w, w.hidden))
    await db_session.flush()
    fid, sym, router = str(f.id), w.sym, Router()  # read now: the run commits (expires) the session
    await _run(db_session, http, ng, router=router)
    rows = [json.loads(x) for x in ng.requests[0]["body"].decode().split("\n") if x]
    [r] = [x for x in rows if x["riga"] == "prezzi"]
    assert (r["esecuzione"], r["simbolo"]) == (fid, sym)
    assert (r["inviato"], r["eseguito"]) == ("2034-06-09T22:30:02+00:00", "2034-06-09T23:30:00+00:00")
    sent, filled = IN_DAY + timedelta(seconds=2), IN_DAY + timedelta(hours=1)
    assert [b["t"] for b in r["barre"]] == [(t + timedelta(minutes=m)).isoformat() for t in (sent, filled) for m in (-2, 6)]
    assert {c[:2] for c in router.calls} == {(sym, Timeframe.m1)} and len(router.calls) == 2


async def test_no_bars_the_file_goes_anyway(db_session, http, ng, world):
    await _fill(db_session, await _order(db_session, world, world.camp))
    out = await _run(db_session, http, ng, router=Router(fail=True))
    assert len(out["sent"]) == 2 and b'"prezzi"' not in ng.requests[0]["body"]
