"""«Storico» for Sestante: the standard push contract, day by day, in parts; the setting; the services status."""

# ruff: noqa: F811  (the `admin` fixture of test_admin_markets_explore, imported then requested)

import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import redis.asyncio as aioredis
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_admin_markets_explore import admin  # noqa: F401

from smtrading.common.db import make_engine
from smtrading.flow.events import collect_events
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.storico import neurograph as ng
from smtrading.storico import partitions
from smtrading.storico.models import StoricoSend
from smtrading.storico.status import storico_status

NIGHT = datetime(2026, 12, 2, 2, 0, tzinfo=UTC)  # 03:00 in Rome
DAY = date(2026, 11, 30)


class Settings:
    neurograph_export_url = "http://ng.test/api/dati/smtrading"
    neurograph_export_key = SecretStr("k-0123456789abcdef")
    storico_prezzi = True


class Fake:
    def __init__(self, answers=None):
        self.requests: list[httpx.Request] = []
        self.answers = answers or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        code = self.answers.get(request.url.path, 201)
        return httpx.Response(code, json={"esito": "ok" if code < 300 else "no", "messaggio": f"risposta {code}"})


@pytest.fixture
async def env(fresh_db, redis_url):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        for sym in ("AAPL", "MSFT"):
            await s.execute(text(
                "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                "VALUES (:s, :d, :t, 1, 2, 0.5, 1.5, 100, 'alpaca')"),
                {"s": sym, "d": DAY, "t": datetime(2026, 11, 30, 5, tzinfo=UTC)})
            for i in range(3):
                await s.execute(text(
                    "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) "
                    "VALUES (:s, :t, 1, 2, 0.5, 1.5, 10, 'alpaca')"),
                    {"s": sym, "t": datetime(2026, 11, 30, 15, i, tzinfo=UTC)})
        await s.execute(text(partitions.month_ddl("price_ticks", date(2026, 11, 1))))
        await s.execute(text(
            "INSERT INTO price_ticks (symbol, ts, bid, ask, last, provider) VALUES "
            "('AAPL', '2026-11-30T15:00:01+00', 1.1, 1.2, 1.15, 'alpaca')"))
        await ng.save_setting(s, {"on": True, "tipi": ["1d", "1m", "prezzi"]})
        await s.commit()
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    yield sm, redis
    await redis.aclose()
    await engine.dispose()


async def _sends(sm):
    async with sm() as s:
        return {(r.tipo, r.giorno): r for r in (await s.scalars(select(StoricoSend))).all()}


async def test_nightly_send_of_every_kind(env):
    sm, redis = env
    fake = Fake()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        out = await ng.run_storico(NIGHT, sessionmaker=sm, http=http, redis=redis, settings=Settings())
    assert {(x["tipo"], x["giorno"], x["esito"]) for x in out["sent"]} == {
        ("1d", "2026-11-30", "confirmed"), ("1m", "2026-11-30", "confirmed"), ("prezzi", "2026-11-30", "confirmed"),
        ("prezzi", "2026-12-01", "confirmed")}  # 01/12: no ticks, one empty part
    by_path = {r.url.path: r for r in fake.requests}
    r1d = by_path["/api/dati/smtrading/storico/1d/2026-11-30"]
    assert r1d.headers["Authorization"] == "Bearer k-0123456789abcdef"
    assert r1d.headers["X-SMT-Export-Id"] == "smtrading:storico/1d:2026-11-30:1-1"
    assert r1d.headers["X-SMT-Rows"] == "2" and r1d.headers["X-SMT-Ultima"] == "1"
    rows = [json.loads(line) for line in r1d.content.decode().split("\n")]
    assert rows[0] == {"simbolo": "AAPL", "giorno": "2026-11-30", "t": "2026-11-30T05:00:00+00:00", "o": "1",
                       "h": "2", "l": "0.5", "c": "1.5", "v": "100", "fornitore": "alpaca"}
    ticks = json.loads(by_path["/api/dati/smtrading/storico/prezzi/2026-11-30"].content)
    assert ticks == {"simbolo": "AAPL", "t": "2026-11-30T15:00:01+00:00", "denaro": "1.1", "lettera": "1.2",
                     "ultimo": "1.15", "volume": None, "fornitore": "alpaca"}
    sends = await _sends(sm)
    assert sends[("1m", DAY)].rows == 6 and sends[("1m", DAY)].status == "confirmed"
    # again: nothing left
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        assert (await ng.run_storico(NIGHT, sessionmaker=sm, http=http, settings=Settings()))["sent"] == []
    # the flow: Storico prezzi -> Sestante
    async with sm() as s:
        events = await collect_events(s, since=NIGHT - timedelta(days=1), until=datetime.now(UTC) + timedelta(1),
                                      limit=50)
    st = [e for e in events if e["id"].startswith("storico:")]
    assert len(st) == 4 and st[0]["path"] == ["sp", "ng"]  # the empty prezzi day too


async def test_parts_stale_and_failures(env):
    sm, redis = env
    fake = Fake()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        r = await ng.send_day(sm, http, Settings.neurograph_export_url, "k", "1m", DAY, 1, part_bytes=300)
    assert r.status == "confirmed" and r.rows == 6
    ids = [q.headers["X-SMT-Export-Id"] for q in fake.requests]
    assert len(ids) > 1 and ids[0].endswith(":1-1") and ids[1].endswith(":1-2")
    assert "X-SMT-Ultima" not in fake.requests[0].headers and fake.requests[-1].headers["X-SMT-Ultima"] == "1"
    assert sum(int(q.headers["X-SMT-Rows"]) for q in fake.requests) == 6

    async with sm() as s:
        await s.execute(text("INSERT INTO storico_sends (tipo, giorno, version, status, sent_at) VALUES "
                             "('1d', :d, 2, 'stale', :t), ('1m', :d, 1, 'rejected', :t)"),
                        {"d": DAY, "t": NIGHT - timedelta(days=1)})
        await s.commit()
        assert await ng.plan(s, "1d", NIGHT, 10) == [(DAY, 3)]
        assert await ng.plan(s, "1m", NIGHT, 10) == []  # rejected: waits for a fix
        assert await ng.plan(s, "prezzi", NIGHT, 10) == [(date(2026, 12, 1), 1), (DAY, 1)]  # 01/12: empty

    fake = Fake({"/api/dati/smtrading/storico/1d/2026-11-30": 503})
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        job = ng.NeurographStoricoJob(sm, http, redis, clock=lambda: NIGHT, settings=Settings())
        out = await job.tick()
        assert out["stop"] and out["sent"][0]["esito"] == "failed"
        assert await job.tick() is None  # paused after a stop
    sends = await _sends(sm)
    assert sends[("1d", DAY)].status == "failed" and sends[("1d", DAY)].version == 3
    assert ("prezzi", DAY) not in sends  # the pass stopped before

    fake = Fake({"/api/dati/smtrading/storico/1d/2026-11-30": 400})
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        await ng.run_storico(NIGHT, sessionmaker=sm, http=http, settings=Settings())
    async with sm() as s:
        assert (await _sends(sm))[("1d", DAY)].status == "rejected"
        n = await s.scalar(text("SELECT count(*) FROM telegram_outbox WHERE text LIKE '%storico dei prezzi%'"))
    assert n == 1


async def test_stale_minute_day_waits_for_the_next_night(env):
    """A 1m day marked stale by the backfill goes again at most once a night: not if its last send was in this
    night's window; failed days as before. A 1d day the same (Sestante's post 40)."""
    sm, _ = env
    this_night = datetime(2026, 12, 2, 0, 30, tzinfo=UTC)  # 01:30 in Rome, after this night's start (01:00)
    last_night = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
    older = DAY - timedelta(days=1)
    async with sm() as s:
        await s.execute(text(
            "INSERT INTO storico_sends (tipo, giorno, version, status, sent_at) VALUES "
            "('1m', :d, 5, 'stale', :tn), ('1m', :o, 2, 'stale', :ln), ('1d', :d, 3, 'stale', :tn)"),
            {"d": DAY, "o": older, "tn": this_night, "ln": last_night})
        await s.commit()
        assert await ng.plan(s, "1m", NIGHT, 10) == [(older, 3)]  # DAY waits: sent this night already
        assert await ng.plan(s, "1d", NIGHT, 10) == []  # 1d too: sent this night already
        assert await ng.plan(s, "1d", NIGHT + timedelta(days=1), 10) == [(DAY, 4)]
        # before this night's start (00:59 in Rome) the night of reference is the previous one, when `older` went
        assert await ng.plan(s, "1m", datetime(2026, 12, 1, 23, 59, tzinfo=UTC), 10) == []
        # the next night it goes
        assert await ng.plan(s, "1m", NIGHT + timedelta(days=1), 10) == [(DAY, 6), (older, 3)]
        # a failed one sent this night is tried again as before
        await s.execute(text("UPDATE storico_sends SET status = 'failed' WHERE tipo = '1m' AND giorno = :d"),
                        {"d": DAY})
        await s.commit()
        assert await ng.plan(s, "1m", NIGHT, 10) == [(DAY, 5), (older, 3)]


async def test_daily_days_never_sent_go_before_the_corrections(env):
    """Sestante's post 40 (13/12/2026): a new symbol's backfill marks almost every daily day stale, and the night,
    most recent first, resent the same stretch without reaching 2015."""
    sm, _ = env
    old = [date(2015, 1, 2), date(2015, 1, 5)]
    async with sm() as s:
        for d in old:
            await s.execute(text(
                "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                "VALUES ('AAPL', :d, :t, 1, 2, 0.5, 1.5, 100, 'alpaca')"),
                {"d": d, "t": datetime(d.year, d.month, d.day, 5, tzinfo=UTC)})
        await s.execute(text("INSERT INTO storico_sends (tipo, giorno, version, status, sent_at) "
                             "VALUES ('1d', :d, 5, 'stale', :t)"), {"d": DAY, "t": NIGHT - timedelta(days=1)})
        await s.commit()
        assert await ng.plan(s, "1d", NIGHT, 10) == [(old[1], 1), (old[0], 1), (DAY, 6)]
        assert await ng.plan(s, "1d", NIGHT, 1) == [(old[1], 1)]  # the pass is full: the correction waits


async def test_off_outside_the_night_or_without_key(env):
    sm, _ = env
    async with httpx.AsyncClient(transport=httpx.MockTransport(Fake())) as http:
        assert await ng.run_storico(datetime(2026, 12, 2, 12, tzinfo=UTC), sessionmaker=sm, http=http,
                                    settings=Settings()) is None

        class NoKey(Settings):
            neurograph_export_key = None
        assert await ng.run_storico(NIGHT, sessionmaker=sm, http=http, settings=NoKey()) is None
        async with sm() as s:
            await ng.save_setting(s, {"on": False, "tipi": ["1d"]})
            await s.commit()
        assert await ng.run_storico(NIGHT, sessionmaker=sm, http=http, settings=Settings()) is None


def test_setting_validation():
    assert ng.storico_dto(None) == {"on": False, "tipi": ["1d", "1m"]}
    assert ng.clean_storico({"tipi": ["prezzi", "1d"]}, None)["tipi"] == ["1d", "prezzi"]
    from smtrading.common.errors import SMTError
    with pytest.raises(SMTError):
        ng.clean_storico({"tipi": ["ordini"]}, None)
    with pytest.raises(SMTError):
        ng.clean_storico({"on": "si"}, None)


async def test_services_status(env):
    """The percentage counts the rows of active instruments; a row not done of an instrument out of the catalog
    (inactive, or no longer listed) is «sospeso» (09/12), apart from the to-do and the percentage."""
    sm, redis = env
    await redis.hset(f"storico:righe:{datetime.now(UTC).date()}", mapping={"ticks": 5, "1m": 2})
    async with sm() as s:
        for sym, active in (("AAPL", True), ("MSFT", True), ("CRO-USD", False)):
            await s.merge(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="NASDAQ",
                                     currency="USD", active=active))
        await s.execute(text("INSERT INTO price_backfill (symbol, kind, status, target_ts, bars, calls) VALUES "
                             "('AAPL', '1d', 'done', '2016-12-01', 2500, 1), "
                             "('MSFT', '1d', 'pending', '2016-12-01', 0, 0), "
                             "('CRO-USD', '1d', 'pending', '2016-12-01', 0, 0)"))
        await s.commit()
        st = await storico_status(s, redis, settings=Settings())
    assert set(st["spazio"]) == {"price_ticks", "bars_1m", "bars_1d"}
    assert st["spazio"]["bars_1m"]["partizioni"] > 10 and st["byte_totali"] > 0
    assert st["righe_oggi"] == {"prezzi": 5, "1m": 2, "1d": 0}
    k = st["recupero"]["1d"]
    assert (k["simboli"], k["fatti"], k["da_fare"], k["sospesi"]) == (3, 1, 1, 1)
    assert k["percentuale"] == 50.0 and k["candele"] == 2500


async def test_routes(admin):
    r = await admin.client.get("/api/storico-prezzi/neurograph")
    assert r.status_code == 200, r.text
    assert r.json()["on"] is False and r.json()["tipi_ammessi"] == [
        "1d", "1m", "prezzi", "notizie", "macro", "sentimento", "previsioni", "eventi"]
    r = await admin.client.put("/api/storico-prezzi/neurograph", json={"on": True, "tipi": ["1d"]})
    assert r.status_code == 200 and r.json()["on"] is True and r.json()["tipi"] == ["1d"]
    assert (await admin.client.put("/api/storico-prezzi/neurograph", json={"tipi": ["x"]})).status_code == 400
    r = await admin.client.get("/api/storico-prezzi/stato")
    assert r.status_code == 200 and "spazio" in r.json()


async def test_empty_days_of_the_light_kinds_go_as_one_empty_part(env):
    """A past day without rows of a light kind (here `eventi`, from its first day on) goes once as one empty part, so
    Sestante knows it complete; a day with rows as before; 1d and 1m skip the days without bars (a weekend)."""
    sm, redis = env
    first = date(2026, 11, 27)  # a Friday: the first event
    async with sm() as s:
        await s.execute(text(
            "INSERT INTO calendar_events (event_key, source, kind, title, event_date, first_seen_at, updated_at) "
            "VALUES ('k1', 'fmp', 'macro', 'CPI', '2026-11-27', :t, :t), "
            "('k2', 'fmp', 'macro', 'PMI', '2026-11-30', :u, :u)"),
            {"t": datetime(2026, 11, 27, 9, tzinfo=UTC), "u": datetime(2026, 11, 30, 9, tzinfo=UTC)})
        await s.execute(text(
            "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
            "VALUES ('AAPL', '2026-11-27', '2026-11-27T05:00:00+00', 1, 2, 0.5, 1.5, 100, 'alpaca')"))
        await s.commit()
        assert await ng.plan(s, "eventi", NIGHT, 10) == [
            (date(2026, 12, 1), 1), (DAY, 1), (date(2026, 11, 29), 1), (date(2026, 11, 28), 1), (first, 1)]
        # the weekend 28-29/11 and 01/12 have no bars: not a day of the 1d series
        assert [d for d, _ in await ng.plan(s, "1d", NIGHT, 10) if d >= first] == [DAY, first]
        assert [d for d, _ in await ng.plan(s, "1m", NIGHT, 10)] == [DAY]
        await ng.save_setting(s, {"on": True, "tipi": ["eventi"]})
        await s.commit()
    fake = Fake()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        out = await ng.run_storico(NIGHT, sessionmaker=sm, http=http, redis=redis, settings=Settings())
    assert {(x["giorno"], x["righe"], x["esito"]) for x in out["sent"]} == {
        ("2026-12-01", 0, "confirmed"), ("2026-11-30", 1, "confirmed"), ("2026-11-29", 0, "confirmed"),
        ("2026-11-28", 0, "confirmed"), ("2026-11-27", 1, "confirmed")}
    empty = next(r for r in fake.requests if r.url.path.endswith("/eventi/2026-11-28"))
    assert empty.content == b"" and empty.headers["X-SMT-Rows"] == "0"
    assert empty.headers["X-SMT-Export-Id"] == "smtrading:storico/eventi:2026-11-28:1-1"
    assert empty.headers["X-SMT-Parte"] == "1" and empty.headers["X-SMT-Ultima"] == "1"
    assert len([r for r in fake.requests if r.url.path.endswith("/eventi/2026-11-28")]) == 1
    full = next(r for r in fake.requests if r.url.path.endswith("/eventi/2026-11-30"))
    assert json.loads(full.content)["titolo"] == "PMI"
    # sent once: nothing left
    async with sm() as s:
        assert await ng.plan(s, "eventi", NIGHT, 10) == []


async def test_empty_price_days_start_at_the_first_collected_day(env):
    """`prezzi` sends its empty days too, from the first day with ticks (not from its partition's first day)."""
    sm, _ = env
    async with sm() as s:
        assert await ng.first_day(s, "prezzi", NIGHT) == DAY
        assert await ng.plan(s, "prezzi", NIGHT, 10) == [(date(2026, 12, 1), 1), (DAY, 1)]


# --- the reads of the price days (revisione velocità 15/12/2026) ----------------------------------------------------

# the read of a minute day before 15/12/2026: the payload sent to Sestante must stay byte for byte the same
OLD_1M = ("SELECT symbol, ts, open, high, low, close, volume, provider FROM bars_1m WHERE ts >= :a AND ts < :b "
          "ORDER BY ts, symbol")
OLD_1D = ("SELECT symbol, day, ts, open, high, low, close, volume, provider FROM bars_1d WHERE day = :d "
          "ORDER BY symbol")
OLD_DAYS = "SELECT DISTINCT day FROM bars_1d WHERE day >= :a AND day <= :b"


def _statements(sm):
    """The SQL the engine of `sm` runs from now on (a list filled as it goes)."""
    from sqlalchemy import event
    seen: list[str] = []
    event.listen(sm.kw["bind"].sync_engine, "before_cursor_execute",
                 lambda conn, cursor, stmt, params, context, many: seen.append(stmt))
    return seen


async def _fill_minutes(sm, days):
    """Minute bars of several symbols written symbol by symbol (the backfill's order, the rows out of time order),
    one only from the ticks (no backfill row), with equal timestamps across symbols and a null volume."""
    async with sm() as s:
        for sym in ("ZZZ", "AAPL", "BTC-USD", "MSFT", "EUR-TICKS"):
            for d in days:
                for i in range(0, 50, 7):
                    t = datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC) + timedelta(minutes=i)
                    await s.execute(text(
                        "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) "
                        "VALUES (:s, :t, :o, 2.5, 0.25, 1.125, :v, :p) ON CONFLICT DO NOTHING"),
                        {"s": sym, "t": t, "o": 1 + i / 100, "v": None if sym == "EUR-TICKS" else i * 10,
                         "p": "ticks" if sym == "EUR-TICKS" else "alpaca"})
        await s.commit()


async def _old_body(sm, tipo, sql, params):
    async with sm() as s:
        rows = (await s.execute(text(sql), params)).all()
    return b"\n".join(ng.encode_batch(tipo, rows)), len(rows)


@pytest.mark.parametrize("day", [date(2026, 11, 27), date(2021, 5, 3)])  # a month partition; the default one
async def test_minute_day_payload_is_byte_identical_and_read_by_symbol(env, day):
    """The 1m day is read through the primary key (symbol, ts), symbol by symbol (the BRIN on ts is useless: the
    rows are not in time order), and the payload sent is byte for byte the one of the old read (Sestante's
    contract unchanged), for a day in a month partition and one in the default partition."""
    sm, _ = env
    await _fill_minutes(sm, [day, day + timedelta(days=1), day - timedelta(days=1)])
    a, b = ng._bounds(day)
    want, n = await _old_body(sm, "1m", OLD_1M, {"a": a, "b": b})
    assert n == 5 * 8
    seen = _statements(sm)
    fake = Fake()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        r = await ng.send_day(sm, http, Settings.neurograph_export_url, "k", "1m", day, 1)
    assert r.status == "confirmed" and r.rows == n
    assert len(fake.requests) == 1 and fake.requests[0].content == want
    read = [q for q in seen if "FROM bars_1m" in q and "ORDER BY ts, symbol" in q]
    assert len(read) == 1 and "symbol = ANY" in read[0]
    assert any("enable_seqscan" in q for q in seen) and any("enable_bitmapscan" in q for q in seen)
    # in parts too: the same bytes, split
    fake = Fake()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        await ng.send_day(sm, http, Settings.neurograph_export_url, "k", "1m", day, 1, part_bytes=700)
    assert len(fake.requests) > 1 and b"\n".join(q.content for q in fake.requests) == want


async def test_daily_day_payload_is_byte_identical(env):
    sm, _ = env
    async with sm() as s:
        for sym in ("ZZZ", "BRK.B", "AAA"):
            await s.execute(text(
                "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                "VALUES (:s, :d, :t, 1.10, 2, 0.5, 1.5, NULL, 'yahoo')"),
                {"s": sym, "d": DAY, "t": datetime(2026, 11, 30, 5, tzinfo=UTC)})
        await s.commit()
    want, n = await _old_body(sm, "1d", OLD_1D, {"d": DAY})
    fake = Fake()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        r = await ng.send_day(sm, http, Settings.neurograph_export_url, "k", "1d", DAY, 1)
    assert r.rows == n == 5 and fake.requests[0].content == want


async def test_daily_days_without_a_full_scan(env):
    """`plan` for 1d finds the days with bars without `SELECT DISTINCT day` (a full read of every year's
    partition at every pass): the same days, across partitions and years, gaps included."""
    sm, _ = env
    days = [date(2015, 1, 2), date(2015, 12, 31), date(2016, 1, 4), date(2019, 7, 1), date(2026, 11, 27)]
    async with sm() as s:
        for d in days:
            await s.execute(text(
                "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                "VALUES ('AAPL', :d, :t, 1, 2, 0.5, 1.5, 100, 'alpaca') ON CONFLICT DO NOTHING"),
                {"d": d, "t": datetime(d.year, d.month, d.day, 5, tzinfo=UTC)})
        await s.commit()
        last = date(2026, 11, 30)
        want = set((await s.scalars(text(OLD_DAYS), {"a": ng.FIRST_1D, "b": last})).all())
        assert await ng.days_with_bars_1d(s, ng.FIRST_1D, last) == want
        assert await ng.days_with_bars_1d(s, date(2015, 12, 31), date(2019, 7, 1)) == {
            date(2015, 12, 31), date(2016, 1, 4), date(2019, 7, 1)}
    seen = _statements(sm)
    async with sm() as s:
        planned = await ng.plan(s, "1d", NIGHT, 100)
    assert [d for d, _ in planned] == sorted(want, reverse=True)
    assert not any("DISTINCT day" in q for q in seen)


async def test_new_daily_partitions_get_the_day_index(env):
    """The index on bars_1d(day) is on the parent: a year partition created later (the worker's `year_ddl`) gets
    it too, and a day is read through it."""
    sm, _ = env
    async with sm() as s:
        await s.execute(text(partitions.year_ddl("bars_1d", 2031)))
        await s.commit()
        names = set((await s.scalars(text(
            "SELECT indexrelid::regclass::text FROM pg_index WHERE indrelid = 'bars_1d_y2031'::regclass"))).all())
        assert "bars_1d_y2031_day_idx" in names or any(n.endswith("_day_idx") for n in names), names
        parent = (await s.execute(text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = 'ix_bars_1d_day'"))).scalar_one()
        assert parent is True
