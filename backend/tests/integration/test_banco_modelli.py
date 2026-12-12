"""`modelli-valuta` on a real database: the «banco di prova» reads our news, classifications and daily bars frozen
by --fino-a, asks a fake llama-swap and writes nothing."""

import io
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.cli import build_parser, run_modelli_valuta
from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.settings import current_version
from smtrading.storico.dati_models import NewsRow
from smtrading.storico.models import Bar1d

NOW = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)


@pytest.fixture
async def env(fresh_db, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", "redis://x"), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        s.add(Instrument(symbol="AAPL", name="Apple Inc.", asset_class=AssetClass.us_equity, market="NASDAQ",
                         currency="USD"))
        v = await current_version(s)
        for i, title in enumerate(("Apple shares rise after iPhone sales beat", "Apple faces EU fine",
                                   "Apple to invest in AI servers", "Apple news after fino_a")):
            when = NOW - timedelta(hours=i + 1) if i < 3 else NOW + timedelta(hours=1)
            row = NewsRow(link_key=f"lk{i}", title_key=f"tk{i}", title=title, provider="yahoo", published_at=when,
                          first_seen_at=when, symbols=["AAPL"], link=f"https://example.test/{i}")
            s.add(row)
            await s.flush()
            s.add(NewsClassification(news_id=row.id, version=v, model="qwen3-4b-instruct-2507", esito="ok",
                                     simbolo_modello="AAPL", simbolo="AAPL", tipo="utili", direzione="positiva",
                                     importanza=2, grave_modello=False, grave_regola=False, motivo="m"))
        start = date(2025, 6, 1)
        for d in range(400):
            day = start + timedelta(days=d)
            px = Decimal(str(round(100 + 0.4 * d, 2)))
            s.add(Bar1d(symbol="SPY", day=day, ts=datetime(day.year, day.month, day.day, 21, tzinfo=UTC), open=px,
                        high=px, low=px, close=px, volume=Decimal(1000), provider="test"))
        await s.commit()
    yield sm
    await engine.dispose()


def http(seen: list[dict]):
    card = json.dumps({"motivo": "m", "simbolo": "AAPL", "tipo": "utili", "direzione": "positiva",
                       "grave_negativa": False, "importanza": 2})

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/logs":
            return httpx.Response(200, text="")
        body = json.loads(req.content)
        seen.append(body)
        system = body["messages"][0]["content"]
        content = card if "Titolo:" in body["messages"][-1]["content"] else (
            json.dumps({"riassunto": "Il titolo è salito dopo le vendite, ma in Europa arriva una multa e la società "
                                     "investe nei server per l'intelligenza artificiale: un quadro misto per gli "
                                     "agenti, che devono leggere le notizie con attenzione prima di decidere.",
                        "simboli": ["AAPL"]}) if "Riassumi" in system or "riassum" in system.lower() else "{}")
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def counts(sm):
    async with sm() as s:
        conn = await s.get(Connector, "local_llm")
        return (await s.scalar(select(func.count()).select_from(NewsClassification)),
                await s.scalar(select(func.count()).select_from(NewsRow)),
                await s.scalar(select(func.count()).select_from(Bar1d)),
                conn.health_status if conn else None, conn.last_checked_at if conn else None)


async def test_banco_reads_our_data_frozen_and_writes_nothing(env, tmp_path):
    before = await counts(env)
    seen: list[dict] = []
    args = build_parser().parse_args([
        "modelli-valuta", "--uso", "notizie", "--uso", "riassunti", "--uso", "previsione", "--modello", "qwen3-14b",
        "--modello", "ingenuo", "--modello", "deriva", "--simbolo", "SPY", "--fino-a", NOW.isoformat(),
        "--out", str(tmp_path / "banco.json"),
        # the frozen sample of our news (the gold set, banco/casi/notizie_oro.json since 11/12, is read otherwise)
        "--notizie-salvate"])
    buf = io.StringIO()
    async with http(seen) as h:
        code, last = await run_modelli_valuta(args, env, h, now=NOW, out=buf)
    assert code == 0, last
    rows = {(r["uso"], r["modello"]): r for r in map(json.loads, buf.getvalue().splitlines())}
    assert set(rows) == {("notizie", "qwen3-14b"), ("riassunti", "qwen3-14b"), ("previsione", "ingenuo"),
                         ("previsione", "deriva")}
    notizie = rows[("notizie", "qwen3-14b")]
    assert notizie["stato"] == "ok" and notizie["metriche"]["valuta"]["campione"]["lette"] == 3  # not the later one
    assert notizie["punteggio"] == 100.0
    riassunti = rows[("riassunti", "qwen3-14b")]
    assert any(c["id"] == "notizie-AAPL" for c in riassunti["dettaglio"])
    assert rows[("previsione", "ingenuo")]["punteggio"] == 50.0
    assert rows[("previsione", "deriva")]["punteggio"] > 90  # a straight line
    rep = json.loads(last)["banco"]
    assert rep["fino_a"] == NOW.isoformat()
    assert rep["usi"]["previsione"]["consigliato"]["modello"] == "deriva"
    assert json.loads((tmp_path / "banco.json").read_text(encoding="utf-8")) == rep
    assert await counts(env) == before
