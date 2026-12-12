"""`GET /api/portfolios/equity-history?range=`: the «Andamento» chart of the dashboard and
of the portfolio detail, from the `equity_snapshots`. Readable by the viewer."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import update
from test_admin_users import env  # noqa: F401

from smtrading.events import discard_post_commit
from smtrading.goals.models import BenchmarkSnapshot, Goal
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import EquitySnapshot, SnapshotKind

D = Decimal
ROME = ZoneInfo("Europe/Rome")
MON, WED, FRI = 8, 10, 12  # March 2027
URL = "/api/portfolios/equity-history"


def rome(day: int, h: int, m: int = 0) -> datetime:
    return datetime(2027, 3, day, h, m, tzinfo=ROME).astimezone(UTC)


NOW = rome(FRI, 18)


async def _portfolio(sm, name: str, *, general: bool = True):
    """A portfolio; `general` (default): on a keyless real-money link (nothing real), so the
    dashboard lists it (owner 09/12: the general views show only the real-money ones), its
    `in_totals` untouched."""
    async with sm() as s:
        p = await create_portfolio(s, name=name, initial_cash=D(0))
        discard_post_commit(s)
        await s.commit()
    if general:
        await _real_money(sm, p.id, in_totals=None)
    return p.id


async def _snap(sm, pid, ts, equity: str, kind=SnapshotKind.periodic) -> None:
    async with sm() as s:
        s.add(EquitySnapshot(
            portfolio_id=pid, ts=ts, kind=kind, equity_eur=D(equity), cash_eur=D(equity),
            exposure_eur=D(0), margin_used_eur=D(0),
            local_date=ts.astimezone(ROME).date() if kind == SnapshotKind.day_open else None))
        await s.commit()


def _clock(monkeypatch, at: datetime = NOW) -> None:
    import smtrading.admin.routes_equity_history as routes

    monkeypatch.setattr(routes, "_now", lambda: at)


async def _archive(sm, pid) -> None:
    async with sm() as s:
        await s.execute(update(Portfolio).where(Portfolio.id == pid)
                        .values(status=PortfolioStatus.archived))
        await s.commit()


async def _get(env, role="viewer", **params):
    email, _ = await env.add_user(role)
    c = await env.client(email)
    r = await c.get(URL, params=params)
    return r


def _points(item) -> list[tuple[str, Decimal]]:
    return [(p["ts"], D(p["equity_eur"])) for p in item["series"]]


async def test_1d_intraday_points_of_live_portfolios(env, monkeypatch):
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Storia A")
    b = await _portfolio(env.sm, "Storia B")
    gone = await _portfolio(env.sm, "Storia archiviata")
    await _snap(env.sm, a, rome(WED, 12), "90")  # older than a day: out of 1d
    await _snap(env.sm, a, rome(FRI, 0, 1), "100", SnapshotKind.day_open)
    await _snap(env.sm, a, rome(FRI, 9), "101")
    await _snap(env.sm, a, rome(FRI, 17, 55), "102.5")
    await _snap(env.sm, b, rome(FRI, 10), "400")
    await _snap(env.sm, gone, rome(FRI, 10), "999")
    await _archive(env.sm, gone)

    r = await _get(env, range="1d")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["range"] == "1d"
    assert body["goal_pct"] is None
    by_name = {p["name"]: p for p in body["portfolios"]}
    assert set(by_name) == {"Storia A", "Storia B"}
    pa = by_name["Storia A"]
    assert pa["id"] == str(a)
    assert [v for _, v in _points(pa)] == [D(100), D(101), D("102.50")]
    assert datetime.fromisoformat(pa["series"][0]["ts"]) == rome(FRI, 0, 1)
    assert (D(pa["first_eur"]), D(pa["last_eur"]), D(pa["change_eur"]), D(pa["change_pct"])) \
        == (D(100), D("102.5"), D("2.5"), D("2.50"))
    assert pa["goal"] is None
    assert [v for _, v in _points(by_name["Storia B"])] == [D(400)]


async def test_hour_ranges_keep_only_their_window(env, monkeypatch):
    """2h / 6h / 12h: every snapshot inside the window, none before it."""
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Ore A")
    for h, v in ((NOW - timedelta(hours=13), "90"), (NOW - timedelta(hours=7), "95"),
                 (NOW - timedelta(hours=3), "98"), (NOW - timedelta(minutes=30), "100")):
        await _snap(env.sm, a, h, v)
    expected = {"2h": [D(100)], "6h": [D(98), D(100)], "12h": [D(95), D(98), D(100)]}
    for rng, values in expected.items():
        r = await _get(env, range=rng)
        assert r.status_code == 200, r.text
        (item,) = r.json()["portfolios"]
        assert [v for _, v in _points(item)] == values, rng


async def test_1w_intraday_with_the_weekly_goal(env, monkeypatch):
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Goal A")
    b = await _portfolio(env.sm, "Goal B")  # created on Wednesday: no Monday day_open
    await _snap(env.sm, a, rome(4, 12), "550")  # 8 days ago: out of 1w
    await _snap(env.sm, a, rome(MON, 0, 1), "600", SnapshotKind.day_open)
    await _snap(env.sm, a, rome(MON, 12), "610")
    await _snap(env.sm, a, rome(FRI, 17), "603")
    await _snap(env.sm, b, rome(WED, 11), "400")

    body = (await _get(env, range="1w")).json()
    assert D(body["goal_pct"]) == D(2)
    by_name = {p["name"]: p for p in body["portfolios"]}
    pa, pb = by_name["Goal A"], by_name["Goal B"]
    assert [v for _, v in _points(pa)] == [D(600), D(610), D(603)]
    goal = pa["goal"]
    assert datetime.fromisoformat(goal["week_start"]) == rome(MON, 0)
    assert (D(goal["base_eur"]), D(goal["target_eur"])) == (D(600), D(612))
    assert (D(pb["goal"]["base_eur"]), D(pb["goal"]["target_eur"])) == (D(400), D(408))


async def test_wtd_starts_on_monday_and_matches_the_weekly_goal(env, monkeypatch):
    """«Settimana in corso»: from the local Monday 00:00, each series opening on its
    Monday day_open (the goal's start), so the «Totale» Σ last / Σ first − 1 is the
    weekly total goal's pct (`goals.progress`) for the same snapshots."""
    from smtrading.goals.progress import goal_progress

    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Sett A")
    b = await _portfolio(env.sm, "Sett B")  # created on Wednesday: no Monday day_open
    await _snap(env.sm, a, rome(7, 23, 55), "590")  # Sunday: before the week
    await _snap(env.sm, a, rome(MON, 0), "595")  # before the day_open: left out
    await _snap(env.sm, a, rome(MON, 0, 1), "600", SnapshotKind.day_open)
    await _snap(env.sm, a, rome(MON, 12), "610")
    await _snap(env.sm, a, rome(FRI, 17), "603.37")
    await _snap(env.sm, b, rome(WED, 11), "400")
    await _snap(env.sm, b, rome(FRI, 17, 30), "411.13")

    body = (await _get(env, range="wtd")).json()
    assert body["range"] == "wtd"
    assert datetime.fromisoformat(body["start"]) == rome(MON, 0)
    assert D(body["goal_pct"]) == D(2)
    by_name = {p["name"]: p for p in body["portfolios"]}
    pa, pb = by_name["Sett A"], by_name["Sett B"]
    assert [v for _, v in _points(pa)] == [D(600), D(610), D("603.37")]
    assert [v for _, v in _points(pb)] == [D(400), D("411.13")]
    assert D(pa["change_pct"]) == D("0.56")
    assert (D(pa["goal"]["base_eur"]), D(pa["goal"]["target_eur"])) == (D(600), D(612))
    (week,) = [g for g in body["goals"] if g["horizon"] == "week" and g["scope"] == "total"]
    assert datetime.fromisoformat(week["period_start"]) == rome(MON, 0)

    firsts = sum(_points(p)[0][1] for p in (pa, pb))
    lasts = sum(_points(p)[-1][1] for p in (pa, pb))
    total_pct = ((lasts / firsts - 1) * 100).quantize(D("0.01"))
    async with env.sm() as s:
        goal = await s.get(Goal, week["goal_id"])
        progress = await goal_progress(s, goal, NOW, ROME)
    assert progress["pct"] == total_pct == D("1.45")  # (1014.50 / 1000 − 1) × 100
    assert D(week["base_eur"]) == progress["start_eur"] == firsts


async def test_wtd_series_downsampled_keeps_the_goal_start(env, monkeypatch):
    """A full week of 5-minute snapshots is thinned to MAX_SERIES_POINTS keeping the first
    point (the Monday day_open, the client's % base) and the last."""
    from smtrading.performance.service import MAX_SERIES_POINTS

    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Fitto")
    t0 = rome(MON, 0, 1)
    async with env.sm() as s:
        s.add(EquitySnapshot(portfolio_id=a, ts=t0, kind=SnapshotKind.day_open,
                             equity_eur=D(1000), cash_eur=D(1000), exposure_eur=D(0),
                             margin_used_eur=D(0), local_date=t0.astimezone(ROME).date()))
        for i in range(1, 1200):
            s.add(EquitySnapshot(portfolio_id=a, ts=t0 + timedelta(minutes=5 * i),
                                 kind=SnapshotKind.periodic, equity_eur=D(1000 + i),
                                 cash_eur=D(0), exposure_eur=D(0), margin_used_eur=D(0)))
        await s.commit()
    (item,) = (await _get(env, range="wtd")).json()["portfolios"]
    points = _points(item)
    assert len(points) <= MAX_SERIES_POINTS
    assert (points[0][1], points[-1][1]) == (D(1000), D(2199))
    assert D(item["first_eur"]) == D(1000)


async def test_1w_without_the_goal_when_it_is_off(env, monkeypatch):
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Goal off")
    await _snap(env.sm, a, rome(MON, 0, 1), "600", SnapshotKind.day_open)
    async with env.sm() as s:
        await s.execute(update(Goal).values(active=False, target_pct=D("1.5")))
        await s.commit()
    body = (await _get(env, range="1w")).json()
    assert body["goal_pct"] is None
    assert body["portfolios"][0]["goal"] is None


async def test_daily_ranges_use_day_opens_and_end_on_the_latest_value(env, monkeypatch):
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Giornaliero")
    old = NOW - timedelta(days=45)
    await _snap(env.sm, a, old, "80", SnapshotKind.day_open)  # out of 1m, in 3m
    await _snap(env.sm, a, old + timedelta(hours=3), "81")
    await _snap(env.sm, a, rome(WED, 0, 1), "100", SnapshotKind.day_open)
    await _snap(env.sm, a, rome(WED, 12), "130")  # intraday: not a daily point
    await _snap(env.sm, a, rome(FRI, 0, 1), "104", SnapshotKind.day_open)
    await _snap(env.sm, a, rome(FRI, 17, 55), "106")  # the latest value closes the curve

    month = (await _get(env, range="1m")).json()["portfolios"][0]
    assert [v for _, v in _points(month)] == [D(100), D(104), D(106)]
    assert D(month["change_pct"]) == D("6.00")
    quarter = (await _get(env, range="3m")).json()["portfolios"][0]
    assert [v for _, v in _points(quarter)] == [D(80), D(100), D(104), D(106)]
    everything = (await _get(env, range="all")).json()["portfolios"][0]
    assert _points(everything) == _points(quarter)


async def test_daily_range_without_day_opens_falls_back_to_every_snapshot(env, monkeypatch):
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Nuovo")
    await _snap(env.sm, a, rome(FRI, 10), "50")
    await _snap(env.sm, a, rome(FRI, 11), "51")
    item = (await _get(env, range="1m")).json()["portfolios"][0]
    assert [v for _, v in _points(item)] == [D(50), D(51)]


async def test_one_portfolio_even_archived_and_empty_series(env, monkeypatch):
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Uno")
    other = await _portfolio(env.sm, "Altro")
    await _snap(env.sm, a, rome(FRI, 10), "50")
    await _snap(env.sm, other, rome(FRI, 10), "70")
    await _archive(env.sm, a)
    body = (await _get(env, range="1d", portfolio_id=str(a))).json()
    assert [p["name"] for p in body["portfolios"]] == ["Uno"]
    assert [v for _, v in _points(body["portfolios"][0])] == [D(50)]

    empty = await _portfolio(env.sm, "Vuoto")
    item = (await _get(env, range="1d", portfolio_id=str(empty))).json()["portfolios"][0]
    assert item["series"] == []
    assert item["first_eur"] is None and item["change_pct"] is None


async def test_invalid_range_and_unknown_portfolio(env, monkeypatch):
    _clock(monkeypatch)
    r = await _get(env, range="2d")
    assert r.status_code == 400, r.text
    assert r.json()["details"]["field"] == "range"
    r = await _get(env, range="1d", portfolio_id="00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404, r.text
    # default range
    r = await _get(env)
    assert r.status_code == 200 and r.json()["range"] == "1m"


async def test_goal_lines_of_the_shown_scope(env, monkeypatch):
    """`goals`: the active goals whose current period overlaps the range, of the shown
    scope (all: total and portfolio goals; one portfolio: its goals only)."""
    from datetime import date

    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Linee A")
    b = await _portfolio(env.sm, "Linee B")
    await _snap(env.sm, a, rome(MON, 0, 1), "600", SnapshotKind.day_open)
    await _snap(env.sm, b, rome(WED, 11), "400")
    async with env.sm() as s:
        s.add(Goal(name="mese B", horizon="month", start_date=date(2027, 3, 1),
                   recurring=False, scope="portfolio", portfolio_id=b,
                   target_pct=D("4"), kind="min", active=True))
        s.add(Goal(name="anno prossimo", horizon="year", start_date=date(2028, 1, 1),
                   recurring=False, scope="total", target_pct=D("10"), kind="min",
                   active=True))  # its period starts after now: not drawn
        s.add(Goal(name="spento", horizon="week", start_date=date(2027, 3, 8),
                   recurring=False, scope="total", target_pct=D("1"), kind="min",
                   active=False))
        await s.commit()

    body = (await _get(env, range="1w")).json()
    lines = {g["name"]: g for g in body["goals"]}
    assert set(lines) == {"settimanale", "mese B"}
    week = lines["settimanale"]
    assert set(week) == {"goal_id", "name", "horizon", "scope", "portfolio_id", "kind",
                         "benchmark", "target_pct", "period_start", "period_end",
                         "base_eur", "target_eur", "current_eur", "flows_eur", "change_eur",
                         "pct", "elapsed_pct", "pace"}
    assert body["benchmarks"] == {}
    assert datetime.fromisoformat(week["period_start"]) == rome(MON, 0)
    assert datetime.fromisoformat(week["period_end"]) == rome(15, 0)
    assert (D(week["base_eur"]), D(week["target_eur"])) == (D(1000), D(1020))
    month = lines["mese B"]
    assert (month["scope"], month["portfolio_id"]) == ("portfolio", str(b))
    assert (D(month["base_eur"]), D(month["target_eur"])) == (D(400), D(416))
    assert datetime.fromisoformat(month["period_start"]) == rome(1, 0)

    email, _ = await env.add_user("viewer")
    c = await env.client(email)
    one = (await c.get(URL, params={"range": "1m", "portfolio_id": str(a)})).json()
    assert one["goals"] == []
    one = (await c.get(URL, params={"range": "1m", "portfolio_id": str(b)})).json()
    assert [g["name"] for g in one["goals"]] == ["mese B"]


async def test_benchmark_series_of_beat_index_goals(env, monkeypatch):
    """A beat_index goal carries kind and benchmark, its target from the benchmark's
    change; `benchmarks` holds the benchmark's EUR change from the period start over the
    range. A max_loss goal's target is the floor."""
    from datetime import date

    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Indice A")
    await _snap(env.sm, a, rome(MON, 0, 1), "1000", SnapshotKind.day_open)
    async with env.sm() as s:
        s.add(Goal(name="indice", horizon="week", start_date=date(2027, 3, 8),
                   recurring=False, scope="portfolio", portfolio_id=a, target_pct=D("1"),
                   kind="beat_index", benchmark="SPY", active=True))
        s.add(Goal(name="rischio", horizon="month", start_date=date(2027, 3, 1),
                   recurring=False, scope="portfolio", portfolio_id=a, target_pct=D("5"),
                   kind="max_loss", active=True))
        for ts, eur in ((rome(5, 22, 30), "90"), (rome(WED, 15), "93.6"),
                        (rome(FRI, 17), "99"), (rome(FRI, 19), "120")):
            s.add(BenchmarkSnapshot(symbol="SPY", ts=ts, price=D(eur), currency="USD",
                                    fx_eur=D(1), price_eur=D(eur)))
        await s.commit()
    body = (await _get(env, range="1w")).json()
    lines = {g["name"]: g for g in body["goals"]}
    assert (lines["indice"]["kind"], lines["indice"]["benchmark"]) == ("beat_index", "SPY")
    assert D(lines["indice"]["target_eur"]) == D(1110)  # +10% of the index, +1 point
    assert (lines["rischio"]["benchmark"], D(lines["rischio"]["target_eur"])) == (None, D(950))
    assert [(datetime.fromisoformat(p["ts"]), D(p["pct"])) for p in body["benchmarks"]["SPY"]
            ] == [(rome(MON, 0), D(0)), (rome(WED, 15), D(4)), (rome(FRI, 17), D(10))]
    one = (await _get(env, range="1d", portfolio_id=str(a))).json()
    assert [D(p["pct"]) for p in one["benchmarks"]["SPY"]] == [D(10)]  # within the range

    # a second goal on SPY whose period starts later (Thursday): its period gives the
    # one SPY series (base: the Wednesday row, the latest before Thursday)
    async with env.sm() as s:
        s.add(Goal(name="indice corto", horizon="custom", start_date=date(2027, 3, 11),
                   end_date=date(2027, 3, 20), recurring=False, scope="portfolio",
                   portfolio_id=a, target_pct=D("0"), kind="beat_index", benchmark="SPY",
                   active=True))
        await s.commit()
    body = (await _get(env, range="1w")).json()
    assert list(body["benchmarks"]) == ["SPY"]
    assert [(datetime.fromisoformat(p["ts"]), D(p["pct"])) for p in body["benchmarks"]["SPY"]
            ] == [(rome(11, 0), D(0)), (rome(FRI, 17), D("5.77"))]


async def test_portfolio_out_of_totals(env, monkeypatch):
    """A portfolio with in_totals false is listed (flag `in_totals`) with its own goals,
    but left out of the total goals' base and gets no weekly `goal`."""
    from datetime import date

    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Conta A")
    s = await _portfolio(env.sm, "Sfida S")
    await _snap(env.sm, a, rome(MON, 0, 1), "600", SnapshotKind.day_open)
    await _snap(env.sm, s, rome(MON, 0, 1), "1000", SnapshotKind.day_open)
    async with env.sm() as session:
        await session.execute(update(Portfolio).where(Portfolio.id == s)
                              .values(in_totals=False))
        session.add(Goal(name="sfida", horizon="custom", start_date=date(2027, 3, 8),
                         end_date=date(2027, 3, 12), recurring=False, scope="portfolio",
                         portfolio_id=s, target_pct=D("4"), kind="min", active=True))
        await session.commit()

    body = (await _get(env, range="1w")).json()
    by_name = {p["name"]: p for p in body["portfolios"]}
    assert (by_name["Conta A"]["in_totals"], by_name["Sfida S"]["in_totals"]) == (True, False)
    assert by_name["Sfida S"]["goal"] is None
    assert D(by_name["Conta A"]["goal"]["base_eur"]) == D(600)
    lines = {g["name"]: g for g in body["goals"]}
    assert (D(lines["settimanale"]["base_eur"]), D(lines["settimanale"]["target_eur"])) == (
        D(600), D(612))
    assert (D(lines["sfida"]["base_eur"]), D(lines["sfida"]["target_eur"])) == (
        D(1000), D(1040))


async def test_goal_range_is_the_focus_goal_period_and_matches_its_progress(env, monkeypatch):
    """`goal`: from the focus goal's period start (the weekly total goal here), each series
    opening on the goal's own start (the Monday day_open, else the earliest snapshot of
    the period), one point a day closed by the latest: the «Totale» change is the goal's
    progress. The goal line carries current, pct, elapsed and the linear pace in EUR."""
    from smtrading.goals.progress import goal_progress

    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Fuoco A")
    b = await _portfolio(env.sm, "Fuoco B")  # created on Wednesday: no Monday day_open
    await _snap(env.sm, a, rome(7, 23, 55), "590")  # Sunday: before the period
    await _snap(env.sm, a, rome(MON, 0, 1), "600", SnapshotKind.day_open)
    await _snap(env.sm, a, rome(MON, 12), "610")  # intraday: not a daily point
    await _snap(env.sm, a, rome(WED, 0, 1), "605", SnapshotKind.day_open)
    await _snap(env.sm, a, rome(FRI, 17), "603.37")
    await _snap(env.sm, b, rome(WED, 11), "400")
    await _snap(env.sm, b, rome(11, 0, 1), "402", SnapshotKind.day_open)
    await _snap(env.sm, b, rome(FRI, 17, 30), "411.13")

    body = (await _get(env, range="goal")).json()
    assert body["range"] == "goal"
    assert datetime.fromisoformat(body["start"]) == rome(MON, 0)
    (week,) = [g for g in body["goals"] if g["goal_id"] == body["focus_goal_id"]]
    assert (week["name"], week["scope"], week["kind"]) == ("settimanale", "total", "min")
    by_name = {p["name"]: p for p in body["portfolios"]}
    pa, pb = by_name["Fuoco A"], by_name["Fuoco B"]
    assert [v for _, v in _points(pa)] == [D(600), D(605), D("603.37")]
    assert [v for _, v in _points(pb)] == [D(400), D(402), D("411.13")]

    async with env.sm() as s:
        progress = await goal_progress(s, await s.get(Goal, week["goal_id"]), NOW, ROME)
    change = sum(D(p["change_eur"]) for p in (pa, pb))
    assert change == progress["current_eur"] - progress["start_eur"] == D("14.50")
    assert (D(week["base_eur"]), D(week["current_eur"]), D(week["pct"])) == (
        progress["start_eur"], progress["current_eur"], progress["pct"])
    assert D(week["elapsed_pct"]) == progress["elapsed_pct"] == D(95)  # Fri 18:00
    # 1000 € × 2% × elapsed: Monday to Friday midnights, then now
    assert [(datetime.fromisoformat(p["ts"]), D(p["eur"])) for p in week["pace"]] == [
        (rome(MON, 0), D(0)), (rome(9, 0), D(4)), (rome(WED, 0), D(8)),
        (rome(11, 0), D(12)), (rome(FRI, 0), D(16)), (NOW, D(19))]


async def test_goal_range_without_a_focus_goal_is_one_month(env, monkeypatch):
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Senza fuoco")
    await _snap(env.sm, a, rome(MON, 0, 1), "600", SnapshotKind.day_open)
    async with env.sm() as s:
        await s.execute(update(Goal).values(active=False))
        await s.commit()
    body = (await _get(env, range="goal")).json()
    assert body["focus_goal_id"] is None
    assert datetime.fromisoformat(body["start"]) == NOW - timedelta(days=30)
    assert [v for _, v in _points(body["portfolios"][0])] == [D(600)]


async def test_goal_range_of_a_portfolio_is_its_own_goal(env, monkeypatch):
    """The portfolio page: over `goal` the focus is that portfolio's own min goal running
    today (its period, its progress); a portfolio without one (counted in the total goal
    only, or out of the totals) gets `1m` and no focus goal."""
    from datetime import date

    _clock(monkeypatch)
    own = await _portfolio(env.sm, "Con obiettivo")
    plain = await _portfolio(env.sm, "Senza obiettivo")
    out = await _portfolio(env.sm, "Fuori dai totali")
    await _snap(env.sm, own, rome(WED, 0, 1), "800", SnapshotKind.day_open)
    await _snap(env.sm, own, rome(FRI, 17), "812")
    await _snap(env.sm, plain, rome(MON, 0, 1), "500", SnapshotKind.day_open)
    await _snap(env.sm, out, rome(MON, 0, 1), "300", SnapshotKind.day_open)
    async with env.sm() as s:
        await s.execute(update(Portfolio).where(Portfolio.id == out).values(in_totals=False))
        s.add(Goal(name="tre giorni", horizon="custom", start_date=date(2027, 3, WED),
                   end_date=date(2027, 3, 16), recurring=False, scope="portfolio",
                   portfolio_id=own, target_pct=D("3"), kind="min", active=True))
        await s.commit()

    email, _ = await env.add_user("viewer")
    c = await env.client(email)
    body = (await c.get(URL, params={"range": "goal", "portfolio_id": str(own)})).json()
    (line,) = body["goals"]
    assert body["focus_goal_id"] == line["goal_id"]
    assert (line["name"], line["scope"]) == ("tre giorni", "portfolio")
    assert datetime.fromisoformat(body["start"]) == rome(WED, 0)
    (item,) = body["portfolios"]
    assert [v for _, v in _points(item)] == [D(800), D(812)]
    assert D(item["change_eur"]) == D(line["current_eur"]) - D(line["base_eur"]) == D(12)
    assert line["pace"] and D(line["pace"][0]["eur"]) == D(0)

    for pid in (plain, out):
        body = (await c.get(URL, params={"range": "goal", "portfolio_id": str(pid)})).json()
        assert body["focus_goal_id"] is None  # the total goal is never a portfolio's focus
        assert body["goals"] == []
        assert datetime.fromisoformat(body["start"]) == NOW - timedelta(days=30)


async def _real_money(sm, pid, *, kind="alpaca_live", state="armed",
                      in_totals: bool | None = False) -> None:
    """Links `pid` to a keyless real-money link (nothing real), out of the totals as the
    real accounts are (owner 08/12; `in_totals=None`: left as it is)."""
    import uuid

    from smtrading.brokers.models import BrokerLink

    async with sm() as s:
        link = BrokerLink(name=f"R-{uuid.uuid4().hex[:8]}", kind=kind, live_state=state)
        s.add(link)
        await s.flush()
        values: dict = {"broker_link_id": link.id}
        if in_totals is not None:
            values["in_totals"] = in_totals
        await s.execute(update(Portfolio).where(Portfolio.id == pid).values(**values))
        await s.commit()


async def test_real_money_portfolios_are_listed_flagged_real(env, monkeypatch):
    """Owner 08/12, «i conti reali si vedano come gli altri»: a real-money portfolio (any
    live state) is in the chart with its series, flagged `real` (the client draws it
    apart, never in the «Totale»). Owner 09/12, «ora i conti da far apparire ovunque solo
    quelli reali»: the dashboard lists only them (`general_portfolio_ids`); a simulated
    one (the Laboratorio, a test portfolio) is left out, still readable on its own page."""
    _clock(monkeypatch)
    a = await _portfolio(env.sm, "Conta A", general=False)
    lab = await _portfolio(env.sm, "Laboratorio", general=False)
    rea = await _portfolio(env.sm, "Reale R", general=False)
    rit = await _portfolio(env.sm, "Reale Italia", general=False)
    await _real_money(env.sm, rea)
    await _real_money(env.sm, rit, kind="etoro_live", state="dry_run")
    async with env.sm() as s:
        await s.execute(update(Portfolio).where(Portfolio.id == lab).values(in_totals=False))
        await s.commit()
    for pid, eq in ((a, "600"), (lab, "20000"), (rea, "90"), (rit, "500")):
        await _snap(env.sm, pid, rome(FRI, 9), eq)
        await _snap(env.sm, pid, rome(FRI, 17), str(int(eq) + 1))

    body = (await _get(env, range="1d")).json()
    by_name = {p["name"]: p for p in body["portfolios"]}
    assert {n: (p["real"], p["in_totals"]) for n, p in by_name.items()} == {
        "Reale R": (True, False), "Reale Italia": (True, False)}
    assert [v for _, v in _points(by_name["Reale R"])] == [D(90), D(91)]
    assert D(by_name["Reale R"]["change_eur"]) == D(1)
    one = (await _get(env, range="1d", portfolio_id=str(rea))).json()
    assert [(p["name"], p["real"]) for p in one["portfolios"]] == [("Reale R", True)]
    for pid, name in ((a, "Conta A"), (lab, "Laboratorio")):
        own = (await _get(env, range="1d", portfolio_id=str(pid))).json()
        assert [(p["name"], p["real"]) for p in own["portfolios"]] == [(name, False)]


async def test_flows_are_the_deposits_and_withdrawals_after_the_first_point(env, monkeypatch):
    """Each portfolio carries its deposits and withdrawals (and a reversal of one) after
    its first point up to now, in EUR (`flows`, `flows_eur`): the client takes them out
    of the change so a deposit is not a gain. One before the first point is not in the
    range. (The ledger is immutable: the points are placed around the journals' times.)"""
    from smtrading.portfolios.service import deposit, withdraw

    a = await _portfolio(env.sm, "Con versamenti")
    b = await _portfolio(env.sm, "Senza")
    times = []
    for move, amount in ((deposit, "100"), (deposit, "50"), (withdraw, "10")):
        async with env.sm() as s:
            j = await move(s, a, D(amount), "EUR", author_id="test")
            discard_post_commit(s)
            await s.commit()
            times.append(j.created_at)
    us = timedelta(microseconds=1)
    await _snap(env.sm, a, times[0] + us, "100")  # after the opening deposit
    await _snap(env.sm, a, times[1] + us, "150")
    await _snap(env.sm, a, times[2] + us, "141")
    await _snap(env.sm, b, times[0] + us, "10")
    _clock(monkeypatch, times[2] + 2 * us)

    body = (await _get(env, range="1d")).json()
    by_name = {p["name"]: p for p in body["portfolios"]}
    flows = by_name["Con versamenti"]["flows"]
    assert [(datetime.fromisoformat(f["ts"]), D(f["eur"])) for f in flows] == [
        (times[1], D(50)), (times[2], D(-10))]
    assert D(by_name["Con versamenti"]["flows_eur"]) == D(40)
    assert D(by_name["Con versamenti"]["change_eur"]) == D(41)  # 1 € gained, 40 € moved in
    assert by_name["Senza"]["flows"] == [] and D(by_name["Senza"]["flows_eur"]) == D(0)
