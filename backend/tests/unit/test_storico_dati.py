"""«Storico dei dati»: rows built from what the sources answer (pure), the writer's dedup, the write-through hooks
that never get in the way of a read, the collector's schedule, the Sestante kinds and the river's labels."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.flow import pulses
from smtrading.flow.events import _pulse_event, storico_dati_label
from smtrading.storico import dati, dati_jobs, runtime
from smtrading.storico import neurograph as ng
from smtrading.storico.dati import DataWriter

T = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)


@dataclass(frozen=True)
class News:
    headline: str
    url: str | None
    source: str
    ts: datetime
    symbols: tuple[str, ...]
    summary: str | None = "the article's summary, never kept"


@dataclass(frozen=True)
class Cal:
    symbol: str
    kind: str
    date: date
    data: dict


def test_links_and_titles_are_normalised():
    a = dati.normal_link("HTTPS://www.Reuters.com/markets/fed-cut/?utm_source=x&id=7#top")
    b = dati.normal_link("http://reuters.com/markets/fed-cut?id=7")
    assert a == b == "https://reuters.com/markets/fed-cut?id=7"
    assert dati.normal_link("javascript:alert(1)") is None and dati.normal_link(None) is None
    assert dati.normal_title("  Fed cuts rates — again!  ") == dati.normal_title("FED CUTS RATES AGAIN")


def test_periods():
    assert dati.period_date("2026-11-28") == date(2026, 11, 28)
    assert dati.period_date("2026-10") == date(2026, 10, 1)
    assert dati.period_date("2026-Q3") == date(2026, 7, 1)
    assert dati.period_date("2026-W45") == date(2026, 11, 2)
    assert dati.period_date("2026") == date(2026, 1, 1)
    assert dati.period_date("soon") is None and dati.period_date("2026-13") is None


def test_news_rows_keep_no_body_and_dedup_by_link_or_title_of_the_day():
    rows = dati.news_rows_of_items("yahoo", [
        News("Apple beats", "https://example.com/a?utm_medium=x", "Reuters", T, ("aapl",)),
        News("", "https://example.com/b", "Reuters", T, ()),  # no headline: not kept
    ])
    assert len(rows) == 1
    r = rows[0]
    assert "summary" not in r and r["symbols"] == ["AAPL"] and r["provider"] == "yahoo"
    assert r["link_key"] == dati.news_row("finnhub", "Other title", "https://example.com/a", None, T)["link_key"]
    same_title = dati.news_row("rssnews", "APPLE beats!", None, "CoinDesk", T + timedelta(hours=2))
    assert same_title["title_key"] == r["title_key"] and same_title["link_key"] == same_title["title_key"]
    next_day = dati.news_row("rssnews", "Apple beats", None, None, T + timedelta(days=1))
    assert next_day["title_key"] != r["title_key"]
    g = dati.news_rows_of_gdelt([{"title": "Rates", "url": "https://x.it/r", "domain": "x.it",
                                  "language": "Italian", "country": "Italy", "seen_at": "2026-12-04T09:00:00Z"}])
    assert g[0]["language"] == "Italian" and g[0]["published_at"] == datetime(2026, 12, 4, 9, tzinfo=UTC)


def test_macro_sentiment_prediction_and_event_rows():
    m = dati.macro_rows("fred", [{"id": "DGS10", "unit": "%", "frequency": "giornaliera", "value": "4.1",
                                  "date": "2026-12-03", "previous": "4.0", "previous_date": "2026-12-02"},
                                 {"id": "X", "value": None, "date": None}])
    assert [(r["series"], r["obs_date"], r["value"]) for r in m] == [
        ("DGS10", date(2026, 12, 3), Decimal("4.1")), ("DGS10", date(2026, 12, 2), Decimal("4.0"))]
    fg = dati.feargreed_rows({"history": [{"date": "2026-12-04", "value": 22, "classification": "Extreme Fear"}]})
    assert fg[0]["series"] == "fear_greed" and fg[0]["label"] == "Extreme Fear"
    assert dati.vix_rows({"closes": [{"date": "2026-12-03", "close": Decimal("17.2")}]})[0]["value"] == Decimal("17.2")
    cftc = dati.cftc_rows({"markets": [{"id": "EUR", "name": "Euro", "report_date": "2026-12-01", "open_interest": 9,
                                        "speculators": {"net": -1200}, "commercials": {"net": 5}},
                                       {"id": "JPY", "error": "non disponibile"}]})
    assert len(cftc) == 1 and cftc[0]["series"] == "cftc:EUR" and cftc[0]["value"] == Decimal(-1200)
    tone = dati.gdelt_tone_row("x" * 80, {"average": "-1.5", "points": 4}, now=T)
    assert tone["series"].startswith("tono:") and len(tone["series"]) <= 48 and tone["value"] == Decimal("-1.5")
    p = dati.prediction_rows("polymarket", "fed", [
        {"question": "Cut in Dec?", "probability_pct": "71.5", "volume_24h": 1000, "url": "https://p/x",
         "close_date": "2026-12-10"}], now=T)
    assert p[0]["hour"] == datetime(2026, 12, 4, 10, tzinfo=UTC) and p[0]["close_date"] == date(2026, 12, 10)
    ff = dati.forexfactory_rows([{"title": "CPI m/m", "currency": "USD", "time_utc": "2026-12-10T13:30:00Z",
                                  "importance": "high", "forecast": "0.3%", "previous": "0.2%"}])
    assert ff[0]["kind"] == "macro" and ff[0]["actual"] is None and ff[0]["event_date"] == date(2026, 12, 10)
    sec = dati.filing_rows("AAPL", [{"form": "8-K", "filed": "2026-12-01", "title": "Current report",
                                     "link": "https://sec.gov/a", "items": ["2.02"],
                                     "accepted": "2026-12-01T16:05:00.000Z"}])
    assert sec[0]["kind"] == "filing" and sec[0]["event_time"] == datetime(2026, 12, 1, 16, 5, tzinfo=UTC)
    earn = dati.earnings_rows("finnhub", [Cal("AAPL", "earnings", date(2027, 1, 28), {"eps_estimate": "2.1"}),
                                          Cal("AAPL", "dividend", date(2027, 2, 1), {})])
    assert len(earn) == 1 and earn[0]["forecast"] == "2.1" and earn[0]["actual"] is None


def test_writer_drops_identical_rows_and_keeps_changes():
    w = DataWriter(lambda: None, flush_s=3600)
    rows = dati.macro_rows("ecb", [{"id": "ESTR", "value": "1.9", "date": "2026-12-03"}])
    w.offer("macro", rows)
    w.offer("macro", dati.macro_rows("ecb", [{"id": "ESTR", "value": "1.9", "date": "2026-12-03"}]))
    assert w.stats()["tenuti"] == 1 and w.stats()["uguali"] == 1
    w.offer("macro", dati.macro_rows("ecb", [{"id": "ESTR", "value": "1.95", "date": "2026-12-03"}]))  # revised
    w.offer("nope", rows)
    assert w.stats()["tenuti"] == 2 and w.stats()["in_coda"] == 2


async def test_keep_is_a_no_op_without_the_runtime_and_never_raises(monkeypatch):
    assert runtime.current() is None
    dati.keep_news("yahoo", [News("x", None, "s", T, ())])  # nothing installed: nothing happens

    class Rt:
        dati = DataWriter(lambda: None, flush_s=3600)

    monkeypatch.setattr(runtime, "_rt", Rt())
    dati.keep_sentiment(lambda: 1 / 0)  # a bad answer never reaches the caller
    dati.keep_news("yahoo", [News("Apple beats", "https://e.com/a", "s", T, ())])
    assert Rt.dati.stats()["tenuti"] == 1


class FakeSession:
    def __init__(self, fail):
        self.fail = fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def commit(self):
        pass


async def test_a_failed_write_is_counted_and_the_rows_can_come_again(monkeypatch):
    async def boom(session, rows):
        raise RuntimeError("db down")

    monkeypatch.setitem(dati.WRITERS, "macro", boom)
    w = DataWriter(lambda: FakeSession(True), flush_s=3600)
    rows = dati.macro_rows("ecb", [{"id": "ESTR", "value": "1.9", "date": "2026-12-03"}])
    w.offer("macro", rows)
    assert await w.flush() == 0 and w.stats()["errori"] == 1
    w.offer("macro", dati.macro_rows("ecb", [{"id": "ESTR", "value": "1.9", "date": "2026-12-03"}]))
    assert w.stats()["tenuti"] == 2  # forgotten after the failure: offered again


def test_river_label_and_route():
    assert storico_dati_label("notizie", 12, True) == "storico: 12 notizie"
    assert storico_dati_label("macro", 1, False) == "storico: dati macro non scritti"
    p = pulses.Pulse(1, T, pulses.STORICO_D, ("ds", "macro"), pulses.OK, 30)
    e = _pulse_event(p)
    assert e["path"] == ["ds", "sp"] and e["count"] == 30
    p = pulses.Pulse(1, T, pulses.STORICO_D, ("px", "notizie"), pulses.OK, 3)
    assert _pulse_event(p)["path"] == ["px", "sp"]


def test_sestante_kinds_are_off_by_default_and_choosable():
    assert ng.storico_dto(None)["tipi"] == ["1d", "1m"]
    chosen = ng.clean_storico({"tipi": ["eventi", "notizie", "1d"]}, None)["tipi"]
    assert chosen == ["1d", "notizie", "eventi"]

    class R:
        id, title, source, provider, link, symbols, language, country, tone = (
            7, "Apple beats", "Reuters", "yahoo", "https://e.com/a", ["AAPL"], None, None, None)
        published_at = first_seen_at = T
    row = ng.row_of("notizie", R())
    assert row == {"id": 7, "titolo": "Apple beats", "sito": "Reuters", "fornitore": "yahoo",
                   "pubblicata": T.isoformat(), "vista": T.isoformat(), "link": "https://e.com/a",
                   "simboli": ["AAPL"], "lingua": None, "paese": None, "tono": None}


def test_backfill_items_cover_every_macro_source():
    items = dati_jobs.backfill_items()
    assert ("fred", "DGS10") in items and ("ecb", "IRS") in items and ("eurostat", "HICP") in items
    assert len(items) == len(set(items)) == 19


class StubJob(dati_jobs.StoricoDatiJob):
    def __init__(self, now):
        super().__init__(None, None, None, clock=lambda: now)
        self.ran: list[str] = []

    async def news(self):
        self.ran.append("notizie")
        return {}

    async def news_real(self):
        self.ran.append("notizie reali")
        return {}

    async def world(self):
        self.ran.append("mondo")
        return {}

    async def snapshot(self):
        self.ran.append("istantanea")
        return {}


@pytest.mark.parametrize(("rome_hm", "expected"), [
    ((12, 0), ["notizie reali", "notizie", "mondo"]),
    ((23, 20), ["istantanea"]),
    ((3, 0), ["recupero"]),
])
async def test_collector_steps_by_time(monkeypatch, rome_hm, expected):
    from zoneinfo import ZoneInfo

    now = datetime(2026, 12, 4, *rome_hm, tzinfo=ZoneInfo("Europe/Rome")).astimezone(UTC)
    monkeypatch.setattr(runtime, "_rt", object())
    ran = []

    async def fake_backfill(sm, redis):
        ran.append("recupero")

    monkeypatch.setattr(dati_jobs, "backfill_one", fake_backfill)
    job = StubJob(now)
    out = await job.tick()
    assert sorted(job.ran + ran) == sorted(expected) and set(out) == set(expected)
    assert await job.tick() == {}  # done for now: nothing again in the same minute


async def test_real_titles_news_first_and_every_10_minutes(monkeypatch):
    """Review 15/12: the titles of the real-money accounts are read before the rotation, at every pass of 10 minutes;
    the rotation of the others stays at 30 minutes."""
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(runtime, "_rt", object())
    t0 = datetime(2026, 12, 4, 15, 0, tzinfo=ZoneInfo("Europe/Rome")).astimezone(UTC)
    job = StubJob(t0)
    await job.tick()
    assert job.ran[:2] == ["notizie reali", "notizie"]
    for minutes, expected in ((5, []), (10, ["notizie reali"]), (20, ["notizie reali"]),
                              (30, ["notizie reali", "notizie"])):
        job.ran.clear()
        job._clock = lambda m=minutes: t0 + timedelta(minutes=m)
        await job.tick()
        assert job.ran == expected, minutes


class Router:
    def __init__(self):
        self.asked: list[str] = []

    async def get_news(self, symbols, limit):
        self.asked += symbols
        if symbols == ["BAD"]:
            raise RuntimeError("refused")
        return [object()]


class FakeRedis:
    def __init__(self):
        self.kv: dict = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None):
        self.kv[k] = v


async def test_news_real_reads_the_real_titles_and_the_rotation_skips_them(monkeypatch):
    from smtrading.storico import backfill

    router, redis = Router(), FakeRedis()
    job = dati_jobs.StoricoDatiJob(None, router, redis, clock=lambda: T)

    async def real():
        return ["BAD", "TSLA", "MSFT"]

    async def followed(_redis):
        return {"AAA", "BBB", "TSLA", "MSFT", "CCC"}

    async def no_rss():
        return "spenta"

    monkeypatch.setattr(job, "_priority_symbols", real)
    monkeypatch.setattr(backfill, "followed_symbols", followed)
    monkeypatch.setattr(job, "_rss", no_rss)
    out = await job.news_real()
    assert router.asked == ["BAD", "TSLA", "MSFT"] and out["simboli"] == ["TSLA", "MSFT"] and out["notizie"] == 2
    router.asked.clear()
    await job.news()
    assert router.asked == ["AAA", "BBB", "CCC"]  # the rotation: only the titles not read first


async def test_priority_symbols_are_capped_and_empty_without_a_database():
    job = dati_jobs.StoricoDatiJob(None, Router(), None, clock=lambda: T)
    assert await job._priority_symbols() == []
    assert dati_jobs.PRIORITY_MAX <= 40


async def test_collector_is_off_without_the_writer():
    assert runtime.current() is None
    assert await StubJob(T).tick() == {}


def test_clean_text_strips_html_scripts_entities_and_cuts_at_a_word():
    assert dati.clean_text("<p>A &amp; B</p><script>alert(1)</script><style>p{}</style>", 50) == "A & B"
    long = "<div>" + " ".join(["parola"] * 2000) + "</div>"
    out = dati.clean_text(long, 100)
    assert len(out) <= 100 and out.endswith("parola") and "<" not in out
    assert dati.clean_text("<p> </p>", 100) is None and dati.clean_text(None, 100) is None


@dataclass(frozen=True)
class NewsWithContent(News):
    content: str | None = None


def test_news_text_kept_only_from_alpaca_and_finnhub_api_fields():
    item = NewsWithContent("Tesla cuts outlook", "https://e.com/t", "benzinga", T, ("TSLA",),
                           summary="Tesla <b>cut</b> its outlook.", content="<p>Full &amp; long body.</p>")
    a = dati.news_rows_of_items("alpaca", [item])[0]
    assert a["_testo"] == ("Full & long body.", "content")
    f = dati.news_rows_of_items("finnhub", [News("Tesla cuts", "https://e.com/f", "x", T, (), summary="S <i>x</i>")])
    assert f[0]["_testo"] == ("S x", "summary")
    for p in ("yahoo", "rssnews", "gdelt"):
        assert "_testo" not in dati.news_rows_of_items(p, [item])[0]
    assert "_testo" not in dati.news_rows_of_items("finnhub", [News("No text", "https://e.com/n", "x", T, (),
                                                                     summary=None)])[0]


def test_news_row_for_sestante_carries_the_current_reading_when_there_is_one():
    class R:
        id, title, source, provider, link, symbols, language, country, tone = (
            7, "BNP cuts Tesla to Underperform", "Reuters", "finnhub", None, ["TSLA"], None, None, None)
        published_at = first_seen_at = T
        c_version, c_model, c_classified_at = "r3-arricchito-1|qwen3-14b", "qwen3-14b", T + timedelta(minutes=9)
        c_riassunto = "BNP Paribas declassa Tesla."
        c_titoli = [  # noqa: RUF012
            {"simbolo": "TSLA", "ruolo": "principale", "direzione": "negativa"}]
        c_direzione, c_importanza, c_grave_modello, c_grave_regola = "negativa", 3, False, True
        fatto_id, n_fonti = 11, 3
    row = ng.row_of("notizie", R())
    assert row["id"] == 7 and row["titolo"] == "BNP cuts Tesla to Underperform"
    assert row["riassunto"] == "BNP Paribas declassa Tesla." and row["titoli"] == R.c_titoli
    assert (row["fatto_id"], row["n_fonti"]) == (11, 3)
    assert row["giudizio"] == {"grave": True, "direzione": "negativa", "importanza": 3}
    assert (row["modello"], row["versione"]) == ("qwen3-14b", "r3-arricchito-1|qwen3-14b")
    assert row["classified_at"] == (T + timedelta(minutes=9)).isoformat()
