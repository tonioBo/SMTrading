"""Lab job data on the database: every set written as Parquet with ``known_at``; the heavy sets
(minute bars, ticks) one file per symbol, streamed."""

from datetime import UTC, date, datetime

import pandas as pd
import pytest
from sqlalchemy import text

from smtrading.lab.data import build_job_data
from smtrading.lab.declaration import parse_declaration


async def _seed(s):
    for i, d in enumerate((date(2024, 3, 4), date(2024, 3, 5))):
        await s.execute(text(
            "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
            "VALUES ('AAA', :d, :ts, 10, 11, 9, :c, 100, 'alpaca')"),
            {"d": d, "ts": datetime(d.year, d.month, d.day, tzinfo=UTC), "c": 10 + i})
    await s.execute(text(
        "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) VALUES "
        "('AAA', '2024-03-04T15:00Z', 10, 10, 10, 10, 5, 'alpaca')"))
    await s.execute(text(
        "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) VALUES "
        "('BBB', '2024-03-04T15:00Z', 20, 20, 20, 20, 5, 'alpaca'), "
        "('BBB', '2024-03-04T15:01Z', 21, 21, 21, 21, 5, 'alpaca'), "
        "('BBB', '2024-03-07T15:00Z', 22, 22, 22, 22, 5, 'alpaca'), "
        "('CCC', '2024-03-04T15:00Z', 30, 30, 30, 30, 5, 'alpaca')"))
    await s.execute(text(
        "INSERT INTO price_ticks (symbol, ts, provider, last) VALUES "
        "('AAA', '2024-03-04T15:00:01Z', 'alpaca', 10)"))
    await s.execute(text(
        "INSERT INTO news_items (link_key, title_key, title, provider, published_at, symbols) "
        "VALUES ('l1', 't1', 'AAA vola', 'rss', '2024-03-04T12:00Z', ARRAY['AAA'])"))
    await s.execute(text(
        "INSERT INTO macro_observations (source, series, obs_date, period, value, frequency) "
        "VALUES ('fred', 'CPI', '2024-02-01', '2024-02', 3.1, 'mensile')"))
    await s.execute(text(
        "INSERT INTO sentiment_points (source, series, day, value) VALUES "
        "('cboe', 'VIX', '2024-03-04', 14)"))
    await s.execute(text(
        "INSERT INTO prediction_quotes (market_key, topic, source, question, probability_pct, "
        "hour) VALUES ('m1', 'fed', 'polymarket', 'Taglio?', 40, '2024-03-04T10:00Z')"))
    await s.execute(text(
        "INSERT INTO calendar_events (event_key, source, kind, title, event_date, event_time, "
        "actual, forecast) VALUES ('e1', 'x', 'macro', 'CPI USA', '2024-03-05', "
        "'2024-03-05T13:30Z', '3.2', '3.1')"))


async def test_every_set_is_written_with_known_at(db_session, tmp_path):
    await _seed(db_session)
    decl = parse_declaration({
        "universe": ["AAA"], "description": "Prova di tutti gli insiemi di dati.",
        "sets": ["bars_1m", "ticks", "news", "macro", "sentiment", "predictions", "events"],
        "macro_series": ["cpi"]})
    counts = await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 5), tmp_path)
    assert counts == {"bars_1d": 2, "bars_1m": 1, "ticks": 1, "news": 1, "macro": 1,
                      "sentiment": 1, "predictions": 1, "events": 2, "instruments": 0}
    for name, n in counts.items():
        if name in ("bars_1m", "ticks"):
            assert not (tmp_path / "data" / f"{name}.parquet").exists()
            files = sorted(p.name for p in (tmp_path / "data" / name).iterdir())
            assert files == ["AAA.parquet"], (name, files)
            df = pd.read_parquet(tmp_path / "data" / name / "AAA.parquet")
        else:
            df = pd.read_parquet(tmp_path / "data" / f"{name}.parquet")
        assert len(df) == n
        if n and name != "instruments":
            assert "known_at" in df.columns, name
    m = pd.read_parquet(tmp_path / "data" / "bars_1m" / "AAA.parquet")
    assert m["known_at"][0] == pd.Timestamp("2024-03-04T15:01Z")
    t = pd.read_parquet(tmp_path / "data" / "ticks" / "AAA.parquet")
    assert t["known_at"][0] == pd.Timestamp("2024-03-04T15:00:01Z") and t["bid"].isna().all()
    macro = pd.read_parquet(tmp_path / "data" / "macro.parquet")
    assert pd.Timestamp(macro["known_at"][0]).date() == date(2024, 3, 30)
    ev = pd.read_parquet(tmp_path / "data" / "events.parquet")
    assert list(ev["stage"]) == ["previsto", "uscito"]


async def test_heavy_sets_one_file_per_symbol_in_chunks(db_session, tmp_path, monkeypatch):
    from smtrading.lab import data as lab_data
    await _seed(db_session)
    monkeypatch.setattr(lab_data, "CHUNK_ROWS", 2)
    decl = parse_declaration({
        "universe": ["AAA", "BBB", "ZZZ"], "description": "Prova delle barre al minuto.",
        "sets": ["bars_1m"]})
    counts = await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 5), tmp_path)
    assert counts["bars_1m"] == 3  # AAA 1 + BBB 2 in the period; CCC is not in the universe
    folder = tmp_path / "data" / "bars_1m"
    assert sorted(p.name for p in folder.iterdir()) == ["AAA.parquet", "BBB.parquet"]
    b = pd.read_parquet(folder / "BBB.parquet")
    assert list(b["close"]) == [20.0, 21.0] and set(b["symbol"]) == {"BBB"}
    assert list(b["known_at"]) == [pd.Timestamp("2024-03-04T15:01Z"),
                                   pd.Timestamp("2024-03-04T15:02Z")]


async def test_too_many_bytes_refused_while_writing(db_session, tmp_path, monkeypatch):
    from smtrading.common.errors import SMTError
    from smtrading.lab import data as lab_data
    await _seed(db_session)
    monkeypatch.setattr(lab_data, "CHUNK_ROWS", 1)
    decl = parse_declaration({
        "universe": ["AAA", "BBB"], "description": "Prova del tetto in byte dei dati.",
        "sets": ["bars_1m"]})
    await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 8), tmp_path / "ok")
    light = sum(f.stat().st_size for f in (tmp_path / "ok" / "data").iterdir() if f.is_file())
    monkeypatch.setattr(lab_data, "MAX_BYTES", light + 1)  # the light files fit, the minutes not
    with pytest.raises(SMTError) as e:
        await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 8),
                             tmp_path / "big")
    assert "dati troppo grandi" in e.value.message
    assert not (tmp_path / "big" / "data").exists()


ALL = ["news", "macro", "sentiment", "predictions", "events"]


async def test_every_light_set_is_counted_before_fetching(db_session):
    """I-9: the rows of every declared light set are counted up front."""
    from smtrading.lab.data import count_rows
    await _seed(db_session)
    decl = parse_declaration({"universe": ["AAA"], "description": "Prova dei conteggi dei dati.",
                              "sets": ALL, "macro_series": ["cpi"]})
    counts = await count_rows(db_session, decl, date(2024, 3, 1), date(2024, 3, 5))
    assert counts == {"bars_1d": 2, "news": 1, "macro": 1, "sentiment": 1, "predictions": 1,
                      "events": 1}


async def test_a_light_set_over_its_cap_is_refused_before_fetching(db_session, tmp_path,
                                                                   monkeypatch):
    from smtrading.common.errors import SMTError
    from smtrading.lab import data as lab_data
    await _seed(db_session)
    monkeypatch.setattr(lab_data, "MAX_LIGHT_ROWS", 0)
    fetched = []
    real = lab_data._rows

    async def spy(session, sql, params):
        fetched.append(sql)
        return await real(session, sql, params)

    monkeypatch.setattr(lab_data, "_rows", spy)
    decl = parse_declaration({"universe": ["AAA"], "description": "Prova del tetto delle notizie.",
                              "sets": ["news"]})
    with pytest.raises(SMTError) as e:
        await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 5), tmp_path)
    assert "dati troppo grandi" in e.value.message and "news" in e.value.message
    assert fetched == [] and not (tmp_path / "data").exists()


async def test_frames_are_built_off_the_event_loop(db_session, tmp_path, monkeypatch):
    from smtrading.lab import data as lab_data
    await _seed(db_session)
    calls = []
    real = lab_data.asyncio.to_thread

    async def spy(fn, *a, **kw):
        calls.append(getattr(fn, "__name__", str(fn)))
        return await real(fn, *a, **kw)

    monkeypatch.setattr(lab_data.asyncio, "to_thread", spy)
    decl = parse_declaration({"universe": ["AAA"], "description": "Prova dei dati fuori dal ciclo.",
                              "sets": ["news"]})
    await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 5), tmp_path)
    assert calls, "frames built on the event loop"


async def _seed_snapshot(s):
    await s.execute(text(
        "INSERT INTO fundamentals_snapshots (day, symbol, provider, collected_at, market_cap, pe, currency) VALUES "
        "('2024-03-04', 'AAA', 'router', '2024-03-04T22:50Z', 1000, 20, 'USD'), "
        "('2024-03-05', 'AAA', 'router', '2024-03-06T00:10Z', 1010, 21, 'USD'), "
        "('2024-03-04', 'ZZZ', 'router', '2024-03-04T22:50Z', 5, 1, 'USD')"))
    await s.execute(text(
        "INSERT INTO sestante_snapshots (day, symbol, tool, asked_at, answered_at, status, message, answer) VALUES "
        "('2024-03-04', 'AAA', 'regime', '2024-03-04T22:51Z', '2024-03-04T22:51:02Z', 'ok', NULL, "
        "'{\"volatility\": {\"level\": \"high\"}}'), "
        "('2024-03-04', 'AAA', 'forecast', '2024-03-04T22:52Z', NULL, 'errore', 'Sestante did not answer', NULL)"))


async def test_fundamentals_daily_known_at_is_collected_at(db_session, tmp_path):
    await _seed(db_session)
    await _seed_snapshot(db_session)
    decl = parse_declaration({"universe": ["AAA"], "description": "Prova dei fondamentali di ogni notte.",
                              "sets": ["fundamentals_daily"]})
    counts = await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 5), tmp_path)
    assert counts["fundamentals_daily"] == 2
    df = pd.read_parquet(tmp_path / "data" / "fundamentals_daily.parquet")
    assert list(df.columns) == ["symbol", "day", "market_cap", "pe", "eps", "dividend_yield", "high_52w",
                                "low_52w", "currency", "provider", "known_at"]
    assert set(df["symbol"]) == {"AAA"}
    assert list(df["known_at"]) == [pd.Timestamp("2024-03-04T22:50Z"), pd.Timestamp("2024-03-06T00:10Z")]
    assert df["pe"].tolist() == [20.0, 21.0]


async def test_sestante_rows_known_at_answer_and_no_errors(db_session, tmp_path):
    import json
    await _seed(db_session)
    await _seed_snapshot(db_session)
    decl = parse_declaration({"universe": ["AAA"], "description": "Prova delle risposte di Sestante.",
                              "sets": ["sestante"]})
    counts = await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 5), tmp_path)
    assert counts["sestante"] == 1
    df = pd.read_parquet(tmp_path / "data" / "sestante.parquet")
    assert list(df.columns) == ["symbol", "day", "tool", "status", "answer", "known_at"]
    row = df.iloc[0]
    assert row["tool"] == "regime" and row["status"] == "ok"
    assert row["known_at"] == pd.Timestamp("2024-03-04T22:51:02Z")
    assert json.loads(row["answer"]) == {"volatility": {"level": "high"}}


async def test_snapshot_sets_are_counted(db_session):
    from smtrading.lab.data import count_rows
    await _seed(db_session)
    await _seed_snapshot(db_session)
    decl = parse_declaration({"universe": ["AAA"], "description": "Prova dei conteggi delle istantanee.",
                              "sets": ["fundamentals_daily", "sestante"]})
    counts = await count_rows(db_session, decl, date(2024, 3, 1), date(2024, 3, 5))
    assert counts == {"bars_1d": 2, "fundamentals_daily": 2, "sestante": 1}


async def test_notizie_classificate_only_current_version(db_session, tmp_path):
    from smtrading.newsllm.models import NewsClassification
    from smtrading.newsllm.settings import current_version
    await _seed(db_session)
    await db_session.execute(text(
        "INSERT INTO news_items (link_key, title_key, title, provider, published_at, first_seen_at, symbols) VALUES "
        "('lc1', 'tc1', 'AAA taglia le stime', 'yahoo', '2024-03-04T12:00Z', '2024-03-04T12:05Z', ARRAY['ZZZ']), "
        "('lc2', 'tc2', 'Fed alza i tassi', 'yahoo', '2024-03-05T12:00Z', '2024-03-05T12:00Z', '{}'), "
        "('lc3', 'tc3', 'BBB news', 'yahoo', '2024-03-05T13:00Z', '2024-03-05T13:00Z', ARRAY['BBB']), "
        "('lc4', 'tc4', 'Ducommun cuts outlook', 'yahoo', '2024-03-05T14:00Z', '2024-03-05T14:00Z', '{}')"))
    ids = dict((await db_session.execute(text(
        "SELECT title_key, id FROM news_items WHERE title_key IN ('tc1', 'tc2', 'tc3', 'tc4')"))).all())
    v = await current_version(db_session)
    for key, sym, version, esito in (("tc1", "AAA", v, "ok"), ("tc1", "AAA", "vecchia|m", "ok"),
                                     ("tc2", None, v, "ok"), ("tc3", "BBB", v, "ok"), ("tc4", "DCO?", v, "ok")):
        # tc4: a company's ticker the check refused (simbolo NULL, simbolo_modello set) — not market-wide news
        db_session.add(NewsClassification(news_id=ids[key], version=version, model="m", esito=esito,
                                          simbolo=None if sym == "DCO?" else sym, simbolo_modello=sym,
                                          tipo="stime_guidance",
                                          direzione="negativa", importanza=3, grave_regola=True, motivo="Taglio"))
    await db_session.flush()
    decl = parse_declaration({"universe": ["AAA"], "description": "Prova delle notizie classificate.",
                              "sets": ["notizie_classificate"]})
    counts = await build_job_data(db_session, decl, date(2024, 3, 1), date(2024, 3, 5), tmp_path)
    assert counts["notizie_classificate"] == 2  # AAA's (current version only) and the market-wide one, not BBB's
    df = pd.read_parquet(tmp_path / "data" / "notizie_classificate.parquet")
    assert list(df.columns) == ["published_at", "title", "source", "provider", "symbols", "simbolo",
                                "simbolo_modello", "tipo", "direzione", "importanza", "grave_modello",
                                "grave_regola", "grave", "motivo", "versione", "known_at"]
    assert set(df["versione"]) == {v}
    assert list(df["known_at"]) == [pd.Timestamp("2024-03-04T12:20Z"), pd.Timestamp("2024-03-05T12:15Z")]
    assert df["grave"].tolist() == [True, True]
