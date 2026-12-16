"""«Schermo TV», the screens added on 28/11 evening: «Mercati di oggi», «Ordini ed
esecuzioni», «Andamento dei conti reali» (display link only, same data for every user, test
portfolios left out like the totals) and the screens the rotation goes through."""
# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import httpx
import pytest
from general_view import link_real_money
from sqlalchemy import select
from test_admin_tv import ALL_SCREENS, VIEWER_SCREENS, _client, _page, _token
from test_admin_users import env  # noqa: F401  (the fixture)
from test_markets_v2 import FakeRaw

from smtrading.activity.models import Decision
from smtrading.agents.models import Agent, AgentPortfolio
from smtrading.common.config import get_settings
from smtrading.engine.models import Fill, Order, OrderSide, OrderStatus, OrderType
from smtrading.flow.cache import clear_all
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.ledger.models import Journal, JournalType
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.risk.models import EquitySnapshot, SnapshotKind
from smtrading.tv import display
from smtrading.tv.models import TvDisplay

NEW = ("markets", "orders", "campaign_chart")


@pytest.fixture(autouse=True)
def _fresh_caches():
    clear_all()
    yield
    clear_all()


async def _links(env):
    admin, _, _ = await _client(env)
    viewer, _, viewer_id = await _client(env, "viewer")
    a = await _page(env, _token((await admin.post("/api/tv/link/rotate")).json()["link"]["url"]))
    v = await _page(env, _token((await viewer.post("/api/tv/link/rotate")).json()["link"]["url"]))
    return admin, viewer, viewer_id, a, v


# -- the rotation's screens --------------------------------------------------------------


async def test_rotation_screens_chosen_in_the_portal_reach_the_tv(env):
    admin, viewer, viewer_id, a, v = await _links(env)
    area = (await viewer.get("/api/tv")).json()
    assert area["display"]["rotation_screens"] == VIEWER_SCREENS  # default: all allowed
    assert [s["key"] for s in area["screens"]] == VIEWER_SCREENS

    r = await viewer.put("/api/tv/display", json={"rotation": True,
                                                   "rotation_screens": ["orders", "markets"]})
    assert r.status_code == 200, r.text
    assert r.json()["display"]["rotation_screens"] == ["markets", "orders"]  # screen order
    sel = (await v.get("/api/tv-display/selection")).json()
    assert sel["rotation"] is True and sel["rotation_screens"] == ["markets", "orders"]
    assert sel["screens"] == VIEWER_SCREENS  # the arrows of the app still go everywhere
    v1 = sel["version"]

    r = await viewer.put("/api/tv/display", json={"rotation_screens": []})
    assert r.status_code == 400 and "almeno una" in r.text
    r = await viewer.put("/api/tv/display", json={"rotation_screens": ["flow", "orders"]})
    assert r.status_code == 400  # the river is for admins only
    r = await viewer.put("/api/tv/display", json={"rotation_screens": ["nope"]})
    assert r.status_code == 400
    assert (await v.get("/api/tv-display/selection")).json()["version"] == v1  # unchanged

    # every allowed screen: stored as «all» (a future screen joins the rotation)
    r = await viewer.put("/api/tv/display", json={"rotation_screens": VIEWER_SCREENS})
    assert r.json()["display"]["rotation_screens"] == VIEWER_SCREENS
    async with env.sm() as s:
        d = await s.get(TvDisplay, viewer_id)
        assert d.rotation_screens is None
        # stored before (or by an admin now a viewer): only what the user may see
        d.rotation_screens = ["flow", "campaign_chart"]
        await s.commit()
    sel = (await v.get("/api/tv-display/selection")).json()
    assert sel["rotation_screens"] == ["campaign_chart"]

    r = await admin.put("/api/tv/display", json={"rotation_screens": ["flow", "health"]})
    assert r.json()["display"]["rotation_screens"] == ["flow", "health"]
    assert (await a.get("/api/tv-display/selection")).json()["screens"] == ALL_SCREENS

    # a new screen is a valid choice of the selection
    r = await viewer.put("/api/tv/display", json={"screen": "campaign_chart"})
    assert r.json()["display"]["screen"] == "campaign_chart"


async def test_new_screens_need_the_display_link(env):
    _, _, _, a, v = await _links(env)
    bare = httpx.AsyncClient(transport=env.transport, base_url="https://192.168.30.7")
    env.clients.append(bare)
    for key in NEW:
        assert (await bare.get(f"/api/tv-display/{key}")).status_code == 401, key
        r = await bare.get(f"/api/tv-display/{key}", headers={"X-SMT-TV-Token": "junk"})
        assert r.status_code == 401
        for page in (a, v):  # same data for admins and viewers: nothing admin-only in them
            r = await page.get(f"/api/tv-display/{key}")
            assert r.status_code == 200, (key, r.text)
            assert r.json()["screen"] == key


# -- «Ordini ed esecuzioni» --------------------------------------------------------------


async def _world(sm):
    async with sm() as s:
        sym = f"TV{uuid.uuid4().hex[:6].upper()}"
        s.add(Instrument(symbol=sym, name=f"{sym} Inc", asset_class=AssetClass.us_equity,
                         market="US", currency="USD"))
        agent = Agent(name=f"PM {uuid.uuid4().hex[:8]}", token_prefix=uuid.uuid4().hex[:8],
                      token_hash="x")
        camp = Portfolio(name=f"C-{uuid.uuid4().hex[:8]}", in_totals=True)
        hidden = Portfolio(name=f"H-{uuid.uuid4().hex[:8]}", in_totals=False)
        s.add_all([agent, camp, hidden])
        await s.flush()
        await link_real_money(s, camp.id)  # owner 09/12: the TV shows the real accounts
        s.add(AgentPortfolio(agent_id=agent.id, portfolio_id=camp.id, permission="trade"))
        await s.commit()
        return sym, agent.id, camp.id, hidden.id


async def _decision_order_fill(sm, sym, agent_id, pid, at, *, reason="Rottura del massimo"):
    async with sm() as s:
        d = Decision(agent_id=agent_id, portfolio_id=pid, kind="proposal", summary="Compro",
                     symbols=[sym], reason=reason, confidence=72,
                     expected={"return_pct": "3.5", "horizon_days": 5}, created_at=at)
        s.add(d)
        await s.flush()
        o = Order(portfolio_id=pid, symbol=sym, side=OrderSide.buy, type=OrderType.market,
                  qty=D(2), status=OrderStatus.filled, filled_qty=D(2), avg_fill_price=D(100),
                  source="agent", decision_id=d.id, created_at=at)
        s.add(o)
        h = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        j = Journal(type=JournalType.TRADE, author_type="system", prev_hash=h,
                    hash=hashlib.sha256(h.encode()).hexdigest())
        s.add(j)
        await s.flush()
        s.add(Fill(order_id=o.id, portfolio_id=pid, symbol=sym, side=OrderSide.buy, qty=D(2),
                   price=D(100), fee_currency="USD", journal_id=j.id, created_at=at,
                   source="sim"))
        await s.commit()
        return d.id, o.id


async def test_orders_today_with_decisions_and_their_orders(env):
    _, _, _, _, v = await _links(env)
    sym, agent_id, camp, hidden = await _world(env.sm)
    now = datetime.now(UTC)
    did, oid = await _decision_order_fill(env.sm, sym, agent_id, camp, now - timedelta(seconds=5))
    await _decision_order_fill(env.sm, sym, agent_id, hidden, now - timedelta(seconds=4),
                               reason="prova nascosta")
    body = (await v.get("/api/tv-display/orders")).json()
    assert set(body) == {"screen", "now", "day", "today", "decisions", "orders", "fills",
                         "notes"}
    assert body["today"] is True
    assert [d["id"] for d in body["decisions"]] == [did]  # the hidden test portfolio left out
    d = body["decisions"][0]
    assert d["action"] == "acquisto" and d["symbols"] == [sym] and d["confidence"] == 72
    assert d["expected"] == {"return_pct": "3.5", "horizon_days": 5}
    assert d["reason"] == "Rottura del massimo" and d["kind_label"] == "proposta"
    assert [o["id"] for o in d["orders"]] == [str(oid)]
    assert d["orders"][0]["status_label"] == "eseguito"
    assert [o["id"] for o in body["orders"]] == [str(oid)]
    assert [f["order_id"] for f in body["fills"]] == [str(oid)]
    assert "prova nascosta" not in str(body)


async def test_orders_nothing_today_shows_the_previous_day(env):
    _, _, _, _, v = await _links(env)
    sym, agent_id, camp, hidden = await _world(env.sm)
    now = datetime.now(UTC)
    then = now - timedelta(days=3)
    did, _ = await _decision_order_fill(env.sm, sym, agent_id, camp, then)
    # a later one on the hidden portfolio does not count as «the last day»
    await _decision_order_fill(env.sm, sym, agent_id, hidden, now - timedelta(days=1))
    body = (await v.get("/api/tv-display/orders")).json()
    from zoneinfo import ZoneInfo

    day = then.astimezone(ZoneInfo(get_settings().tz)).date()
    assert body["today"] is False and body["day"] == day.isoformat()
    assert [d["id"] for d in body["decisions"]] == [did]
    assert body["notes"] == [f"Oggi ancora nulla: ultimi del {day:%d/%m}."]


async def test_orders_empty(env):
    _, _, _, _, v = await _links(env)
    body = (await v.get("/api/tv-display/orders")).json()
    assert body["today"] is True and body["decisions"] == body["orders"] == body["fills"] == []
    assert body["notes"] == ["Nessuna decisione e nessun ordine finora."]


async def test_every_screen_read_counts_on_the_river(env):
    """Database → Schermo TV on the «Fiume dei flussi»: each screen the TV reads (flow.pulses)."""
    from redis.asyncio import Redis

    from smtrading.flow import pulses

    r = Redis.from_url(env.redis_url, decode_responses=True)
    try:
        await pulses.clear(r)
        _, _, _, _, v = await _links(env)
        for screen in ("orders", "orders", "campaign"):
            assert (await v.get(f"/api/tv-display/{screen}")).status_code == 200
        assert await pulses.counted(r, pulses.TV_READ) == [("campaign", "ok", 1), ("orders", "ok", 2)]
    finally:
        await pulses.clear(r)
        await r.aclose()


# -- «Andamento dei conti reali» (screen «campaign_chart») ---------------------------------


def _snap(pid, ts, eur):
    return EquitySnapshot(portfolio_id=pid, ts=ts, kind=SnapshotKind.periodic,
                          equity_eur=D(eur), cash_eur=D(eur), exposure_eur=D(0),
                          margin_used_eur=D(0))


async def test_campaign_chart_day_by_day_without_test_portfolios(env):
    """15/12: the last CHART_DAYS days (today the last), no longer the roadmap's December campaign."""
    from zoneinfo import ZoneInfo

    _, _, _, _, v = await _links(env)
    zone = ZoneInfo(get_settings().tz)
    today = datetime.now(UTC).astimezone(zone).date()
    n = display.CHART_DAYS
    start = today - timedelta(days=n - 1)
    noon = lambda d: datetime(d.year, d.month, d.day, 12, tzinfo=zone)
    async with env.sm() as s:
        a = Portfolio(name=f"A-{uuid.uuid4().hex[:8]}", in_totals=True)
        b = Portfolio(name=f"B-{uuid.uuid4().hex[:8]}", in_totals=True)
        hidden = Portfolio(name=f"H-{uuid.uuid4().hex[:8]}", in_totals=False)
        s.add_all([a, b, hidden])
        await s.flush()
        await link_real_money(s, a.id, b.id)  # owner 09/12: real accounts only
        s.add_all([
            _snap(a.id, noon(start) - timedelta(days=5), 900),  # before: carried in
            _snap(a.id, noon(start), 1000), _snap(a.id, noon(start) + timedelta(hours=3), 1010),
            _snap(b.id, noon(start + timedelta(days=1)), 500),
            _snap(hidden.id, noon(start), 99999),
        ])
        await s.commit()
        names = {a.name, b.name}
    body = (await v.get("/api/tv-display/campaign_chart")).json()
    assert set(body) == {"screen", "now", "period", "days", "total", "total_real",
                         "portfolios", "equity", "notes", "start_at", "end_at", "day_ends"}
    assert body["period"] == {"start": start.isoformat(), "end": today.isoformat()}
    assert body["days"] == [(start + timedelta(days=k)).isoformat() for k in range(n)]
    num = lambda vs: [D(x) if x is not None else None for x in vs]
    mine = {p["name"]: num(p["values"]) for p in body["portfolios"] if p["name"] in names}
    assert mine[a.name] == [1010] * n  # the day's last, carried on
    assert mine[b.name] == [None] + [500] * (n - 1)
    assert all("twin" not in p for p in body["portfolios"])
    # the value at the period start (the last before it) and the instants of the axis
    seeds = {p["name"]: p["start_eur"] for p in body["portfolios"] if p["name"] in names}
    assert (D(seeds[a.name]), seeds[b.name]) == (D(900), None)
    midnight = lambda d: datetime(d.year, d.month, d.day, tzinfo=zone)
    at = lambda raw: datetime.fromisoformat(raw)
    assert at(body["start_at"]) == midnight(start)
    assert at(body["end_at"]) == midnight(today + timedelta(days=1))
    ends = [at(x) for x in body["day_ends"]]
    assert ends[:2] == [midnight(start + timedelta(days=1)), midnight(start + timedelta(days=2))]
    assert ends[-1] == at(body["now"])  # today: now
    assert hidden.name not in {p["name"] for p in body["portfolios"]}
    # only these two portfolios have snapshots in this database
    assert num(body["total"]) == [1010] + [1510] * (n - 1)
    assert body["total_real"] is True  # only real accounts: their sum


async def test_no_campaign_nor_goal_on_the_real_accounts_screens(env):
    """15/12: the December campaign closed on 08/12: neither screen names a campaign or carries a campaign goal,
    even with an active campaign row and an active monthly goal on the total (the old «Mensile +5%» pairing)."""
    from smtrading.campaigns.models import Campaign
    from smtrading.goals.models import Goal

    _, _, _, _, v = await _links(env)
    today = datetime.now(UTC).date()
    async with env.sm() as s:
        s.add(Campaign(name=f"Campagna {uuid.uuid4().hex[:6]}", start_date=today - timedelta(days=3),
                       end_date=today + timedelta(days=3), status="attiva"))
        s.add(Goal(name="mese", horizon="month", start_date=today.replace(day=1), recurring=True, scope="total",
                   target_pct=D(5), kind="min", active=True))
        await s.commit()
    clear_all()
    chart = (await v.get("/api/tv-display/campaign_chart")).json()
    camp = (await v.get("/api/tv-display/campaign")).json()
    assert "campaign" not in chart and "goal" not in chart
    assert set(camp) == {"screen", "now", "equity", "portfolios", "positions", "fills", "notes"}
    assert len(chart["days"]) == display.CHART_DAYS and chart["days"][-1] == chart["period"]["end"]
    assert "campagna" not in str(chart).casefold() and "campagna" not in str(camp).casefold()


# -- «Mercati di oggi» -------------------------------------------------------------------


async def test_markets_indices_followed_titles_and_sectors(env, monkeypatch):
    from smtrading.marketsportal.yahoo import PortalYahoo

    async def enabled(self):
        return True, 600

    monkeypatch.setattr(PortalYahoo, "_connector", enabled)  # no connectors seeded here
    _, _, _, _, v = await _links(env)
    env.app.state.markets_v2_raw = FakeRaw()
    env.app.state.markets_v2 = None
    async with env.sm() as s:
        sym = f"TV{uuid.uuid4().hex[:6].upper()}"
        s.add(Instrument(symbol=sym, name=f"{sym} Inc", asset_class=AssetClass.us_equity,
                         market="US", currency="USD", sector="Tecnologia"))
        p = Portfolio(name=f"C-{uuid.uuid4().hex[:8]}", in_totals=True)
        s.add(p)
        await s.flush()
        await link_real_money(s, p.id)
        s.add(Position(portfolio_id=p.id, symbol=sym, qty=D(3), avg_price=D(10)))
        await s.commit()
    env.qs.set_day_change(sym, D(102), D(100))
    from redis.asyncio import Redis

    r = Redis.from_url(env.redis_url)  # the shared caches of earlier tests
    try:
        keys = [k async for k in r.scan_iter("portal:overview*")]
        keys += [k async for k in r.scan_iter("markets:snapshot:*")]
        if keys:
            await r.delete(*keys)
    finally:
        await r.aclose()
    body = (await v.get("/api/tv-display/markets")).json()
    assert set(body) == {"screen", "now", "open", "closed_note", "last_close_at", "as_of",
                         "stale", "indices", "followed", "followed_more", "sectors", "notes"}
    spx = next(i for i in body["indices"] if i["code"] == "SPX")
    assert spx["label"] == "S&P 500" and spx["value"] == "110.0" and spx["change_pct"] == "10.00"
    assert [f["symbol"] for f in body["followed"]] == [sym]
    assert D(body["followed"][0]["change_pct"]) == 2
    assert body["sectors"]["universe"] == "SP500"
    assert (body["open"] is True) == (body["closed_note"] is None)
    # cached for every TV: a new change is not seen within the cache time
    env.qs.set_day_change(sym, D(200), D(100))
    again = (await v.get("/api/tv-display/markets")).json()
    assert again["followed"] == body["followed"]
    # nothing secret, no portfolio name
    assert p.name not in str(body)
    async with env.sm() as s:
        assert (await s.scalar(select(Position.qty).where(Position.symbol == sym))) == 3


# -- the real-money portfolios (owner 08/12: shown like the others, never summed) --------


async def _real_portfolio(sm) -> Portfolio:
    from smtrading.brokers.models import BrokerLink

    async with sm() as s:
        link = BrokerLink(name=f"R-{uuid.uuid4().hex[:8]}", kind="etoro_live",
                          live_state="armed")
        s.add(link)
        await s.flush()
        real = Portfolio(name=f"R-{uuid.uuid4().hex[:8]}", in_totals=False,
                         broker_link_id=link.id)
        s.add(real)
        await s.commit()
        return real


async def test_orders_screen_shows_the_real_money_portfolios_flagged(env):
    _, _, _, _, v = await _links(env)
    sym, agent_id, camp, hidden = await _world(env.sm)
    real = await _real_portfolio(env.sm)
    now = datetime.now(UTC)
    did, oid = await _decision_order_fill(env.sm, sym, agent_id, camp, now - timedelta(seconds=6))
    rdid, roid = await _decision_order_fill(env.sm, sym, agent_id, real.id,
                                            now - timedelta(seconds=5), reason="conto vero")
    await _decision_order_fill(env.sm, sym, agent_id, hidden, now - timedelta(seconds=4),
                               reason="prova nascosta")
    body = (await v.get("/api/tv-display/orders")).json()
    # owner 09/12: only real accounts (the campaign's one is real too), all flagged
    assert [(d["id"], d["real"]) for d in body["decisions"]] == [(rdid, True), (did, True)]
    assert [(o["id"], o["real"]) for o in body["orders"]] == [(str(roid), True),
                                                             (str(oid), True)]
    assert body["decisions"][0]["orders"][0]["real"] is True
    assert [(f["order_id"], f["real"]) for f in body["fills"]] == [(str(roid), True),
                                                                  (str(oid), True)]
    assert "prova nascosta" not in str(body)


async def test_campaign_screens_show_the_real_money_portfolios_never_summed(env):
    from zoneinfo import ZoneInfo

    _, _, _, _, v = await _links(env)
    zone = ZoneInfo(get_settings().tz)
    today = datetime.now(UTC).astimezone(zone).date()
    start = today - timedelta(days=1)
    noon = lambda d: datetime(d.year, d.month, d.day, 12, tzinfo=zone)
    sym, agent_id, camp, _ = await _world(env.sm)
    real = await _real_portfolio(env.sm)
    async with env.sm() as s:
        s.add_all([_snap(camp, noon(start), 1000), _snap(real.id, noon(start), 500)])
        s.add(Position(portfolio_id=real.id, symbol=sym, qty=D(3), avg_price=D(10)))
        await s.commit()
    await _decision_order_fill(env.sm, sym, agent_id, real.id, datetime.now(UTC))
    chart = (await v.get("/api/tv-display/campaign_chart")).json()
    by_name = {p["name"]: p for p in chart["portfolios"]}
    assert by_name[real.name]["real"] is True
    assert [D(x) for x in by_name[real.name]["values"][-2:]] == [500, 500]
    assert all(p["real"] for p in by_name.values())  # owner 09/12: real accounts only
    # nothing simulated listed: the total is the real accounts' (1 000 + 500)
    assert [D(x) for x in chart["total"][-2:]] == [1500, 1500] and chart["total_real"] is True
    screen = (await v.get("/api/tv-display/campaign")).json()
    ports = {p["name"]: p for p in screen["portfolios"]}
    assert ports[real.name]["real"] is True and D(ports[real.name]["equity_eur"]) == 500
    assert [(p["symbol"], p["real"]) for p in screen["positions"]
            if p["portfolio"] == real.name] == [(sym, True)]
    assert [f["real"] for f in screen["fills"] if f["portfolio"] == real.name] == [True]


async def test_campaign_chart_carries_each_portfolios_deposits_after_its_first_point(env):
    """Owner 09/12: the TV «Andamento» counts like the dashboard's «Conti reali», net of
    deposits and withdrawals: each portfolio carries its `flows` ([{ts, eur}], EUR) after
    its first point on the chart (`start_at` with a value before the start, else the end
    of its first day), as `equity-history` does."""
    from zoneinfo import ZoneInfo

    from smtrading.events import discard_post_commit
    from smtrading.portfolios.service import create_portfolio, deposit

    _, _, _, _, v = await _links(env)
    zone = ZoneInfo(get_settings().tz)
    today = datetime.now(UTC).astimezone(zone).date()
    start = today - timedelta(days=2)
    noon = lambda d: datetime(d.year, d.month, d.day, 12, tzinfo=zone)
    async with env.sm() as s:
        a = await create_portfolio(s, name=f"A-{uuid.uuid4().hex[:8]}", initial_cash=D(0))
        b = await create_portfolio(s, name=f"B-{uuid.uuid4().hex[:8]}", initial_cash=D(0))
        discard_post_commit(s)
        await s.commit()
    async with env.sm() as s:
        await link_real_money(s, a.id, b.id)
        s.add_all([_snap(a.id, noon(start) - timedelta(days=1), 100),
                   _snap(b.id, noon(start), 200)])
        await s.commit()
    async with env.sm() as s:
        j = await deposit(s, a.id, D(50), "EUR", author_id="test")
        discard_post_commit(s)
        await s.commit()
        at = j.created_at
    body = (await v.get("/api/tv-display/campaign_chart")).json()
    by_name = {p["name"]: p for p in body["portfolios"]}
    flows = by_name[a.name]["flows"]
    assert [(datetime.fromisoformat(f["ts"]), D(f["eur"])) for f in flows] == [(at, D(50))]
    assert by_name[b.name]["flows"] == []
