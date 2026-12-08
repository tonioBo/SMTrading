"""The nightly Sestante snapshot on the database and over HTTP: the 300 of the month, the switch, the three tools
(respx on Sestante's «serie» endpoints), errors stored."""

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import respx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.lab import snapshot
from smtrading.lab.snapshot_models import SestanteSnapshot, SnapshotSet
from smtrading.risk.models import AppSetting
from smtrading.storico.models import StoricoSend

D = Decimal
DAY = date(2026, 12, 8)
SERIE = "http://sestante.test/api/serie"
RISCHIO = {"quantili": [0.1, 0.5, 0.9], "ultimo": 101.0, "prezzi": [[99, 101, 103]] * 5,
           "forchetta80": [-0.03, 0.03], "modello": "har", "barre_usate": 600, "sigma_h": 0.02, "eventi": [],
           "versione": {"strumento": "rischio", "codice": "r-7", "allenato_fino": "2026-12-05"}}
REGIME = {"modello": "garch", "volatilita": {"sigma_h_pct": 2.1, "recente_h_pct": 1.9, "percentile": 0.5,
                                             "livello": "normale", "storia_barre": 580},
          "movimento": {"rend_20_pct": 1.0, "rend_60_pct": 2.0, "dal_massimo_20_pct": -1.0,
                        "dal_massimo_252_pct": -3.0, "posizione_252": 0.8, "barre_usate": 252},
          "insieme": None, "eventi": [], "apertura": None}
TENDENZA = {"sopra": True, "distanza_pct": 3.5, "media200": 98.0, "giorni_dall_incrocio": 40, "giorni_osservati": 500,
            "incroci_ultimo_anno": 2, "al": "2026-12-08", "nota": "contesto",
            "versione": {"strumento": "tendenza", "codice": "t-2", "allenato_fino": None}}


async def _sm(url):
    engine = make_engine(url)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _seed_bars(sm, symbols: dict[str, int], days: int, end: date) -> None:
    """`days` daily bars per symbol ending on `end` (weekdays), volume = the given weight."""
    async with sm() as s, s.begin():
        for sym in symbols:
            s.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="NYSE", currency="USD"))
        await s.flush()
        await s.execute(text("""
            INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider)
            SELECT s.symbol, d::date, d::date + interval '4 hours', 100, 101, 99, 100, s.w, 'test'
            FROM unnest(CAST(:syms AS text[]), CAST(:ws AS numeric[])) AS s(symbol, w),
                 generate_series(CAST(:start AS date), CAST(:end AS date), interval '1 day') AS d
            WHERE extract(isodow FROM d) < 6"""),
            {"syms": list(symbols), "ws": list(symbols.values()), "start": end - timedelta(days=days), "end": end})


async def test_month_set_is_top_dollar_volume_and_frozen(fresh_db):
    engine, sm = await _sm(fresh_db)
    try:
        weights = {f"T{i:03d}": 1000 + i for i in range(305)}
        weights["ETFX"] = 10**9  # a fund: never in the set
        await _seed_bars(sm, weights, 120, date(2026, 11, 30))
        async with sm() as s:
            (await s.get(Instrument, "ETFX")).sector = "ETF"
            # a volume that explodes ON the month's first day is not counted
            await s.execute(text("""INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider)
                VALUES ('T000', '2026-12-01', '2026-12-01T04:00:00Z', 100, 101, 99, 100, 1e12, 'test')"""))
            await s.commit()
        async with sm() as s:
            got = await snapshot.month_set(s, "2026-12")
        assert len(got) == 300 and got[0] == "T304" and "T000" not in got and "ETFX" not in got
        async with sm() as s:
            stored = (await s.execute(select(SnapshotSet).order_by(SnapshotSet.rank))).scalars().all()
            assert [r.symbol for r in stored] == got and stored[0].rank == 1
            await s.execute(text("UPDATE bars_1d SET volume = 1e12 WHERE symbol = 'T000'"))
            await s.commit()
        async with sm() as s:
            assert await snapshot.month_set(s, "2026-12") == got  # stored: never recomputed
    finally:
        await engine.dispose()


async def test_switch_is_off_by_default(fresh_db):
    engine, sm = await _sm(fresh_db)
    try:
        store = snapshot.DbStore(sm)
        assert await store.sestante_on() is False
        async with sm() as s, s.begin():
            s.add(AppSetting(key=snapshot.SETTINGS_KEY, value={"sestante_on": True}))
        assert await store.sestante_on() is True
    finally:
        await engine.dispose()


async def test_three_tools_per_symbol_over_http_with_answered_at(fresh_db, monkeypatch):
    for k, v in {"SMT_NEUROGRAPH_URL": SERIE, "SMT_DATABASE_URL": fresh_db, "SMT_REDIS_URL": "redis://unused:6379/0",
                 "SMT_MASTER_KEY": "test-master-key", "SMT_ADMIN_EMAIL": "admin@example.com",
                 "SMT_ADMIN_PASSWORD": "test-password"}.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    engine, sm = await _sm(fresh_db)
    try:
        await _seed_bars(sm, {"AAA": 5000, "BBB": 4000}, 900, DAY)
        async with sm() as s, s.begin():
            s.add(AppSetting(key=snapshot.SETTINGS_KEY, value={"sestante_on": True}))
            s.add(StoricoSend(tipo="1d", giorno=DAY, version=3, status="confirmed", rows=10))
            s.add_all([SnapshotSet(month="2026-12", symbol="AAA", rank=1), SnapshotSet(month="2026-12", symbol="BBB",
                                                                                      rank=2)])
        store = snapshot.DbStore(sm)
        bars = await store.daily_bars("AAA", DAY, 600)
        assert len(bars) == 600 and bars[-1].ts.date() == DAY

        clock_at = [datetime(2026, 12, 8, 22, 50, tzinfo=UTC)]

        def clock():
            clock_at[0] += timedelta(seconds=1)
            return clock_at[0]

        async def no_sleep(_s):
            return None

        with respx.mock(assert_all_called=True) as mock:
            rischio = mock.post(f"{SERIE}/rischio").mock(return_value=httpx.Response(200, json=RISCHIO))
            mock.post(f"{SERIE}/regime").mock(side_effect=lambda req: httpx.Response(
                503 if b'"BBB"' in req.content else 200, json=REGIME))
            mock.post(f"{SERIE}/tendenza").mock(return_value=httpx.Response(200, json=TENDENZA))
            out = await snapshot.snapshot_sestante(store, DAY, clock, call_tool=snapshot.SestanteTools(sm),
                                                   sleep=no_sleep)
        async with sm() as s:
            msgs = [r.message for r in (await s.execute(select(SestanteSnapshot))).scalars()]
        assert out == {"ok": 5, "errore": 1, "senza_barre": 0, "finito": True, "fermato": False}, (out, msgs)
        sent = json.loads(rischio.calls[0].request.content)
        assert sent["chiamante"] == snapshot.CALLER and sent["h"] == 5 and len(sent["barre"]) == 600
        async with sm() as s:
            rows = {(r.symbol, r.tool): r for r in (await s.execute(select(SestanteSnapshot))).scalars()}
        assert len(rows) == 6
        ok = rows[("AAA", "trend")]
        assert ok.status == "ok" and ok.answered_at is not None and ok.answer["above_200d"] is True
        assert ok.versione == TENDENZA["versione"] and "versione" not in ok.answer  # agents' answers unchanged
        assert rows[("AAA", "forecast")].versione == RISCHIO["versione"]
        assert ok.bars_n == 500 and ok.bars_sha256 == snapshot.bars_fingerprint(bars[-500:])
        assert ok.storico_1d == {"version": 3, "status": "confirmed"}
        canon = json.dumps(sent["barre"], sort_keys=True, separators=(",", ":"))  # Sestante can recompute it
        assert rows[("AAA", "forecast")].bars_sha256 == hashlib.sha256(canon.encode()).hexdigest()
        bad = rows[("BBB", "regime")]
        assert bad.status == "errore" and bad.answered_at is None and "Sestante did not answer" in bad.message
        assert bad.http_status == 503 and bad.versione is None
    finally:
        await engine.dispose()
        get_settings.cache_clear()
