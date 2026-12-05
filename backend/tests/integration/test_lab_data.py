"""Lab job data on the database: every set written as Parquet with ``known_at``."""

from datetime import UTC, date, datetime

import pandas as pd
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
        df = pd.read_parquet(tmp_path / "data" / f"{name}.parquet")
        assert len(df) == n
        if n and name != "instruments":
            assert "known_at" in df.columns, name
    macro = pd.read_parquet(tmp_path / "data" / "macro.parquet")
    assert pd.Timestamp(macro["known_at"][0]).date() == date(2024, 3, 30)
    ev = pd.read_parquet(tmp_path / "data" / "events.parquet")
    assert list(ev["stage"]) == ["previsto", "uscito"]
