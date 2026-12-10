"""`newsllm-valuta` (10/12, the 16 GB card): a candidate model re-reads a fixed sample of news already classified by
the current version and is compared with the stored cards; nothing is written."""

import argparse
import io
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.cli import build_parser, run_newsllm_valuta
from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.settings import current_version
from smtrading.storico.dati_models import NewsRow

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def card(simbolo="TSLA", tipo="giudizio_analisti", direzione="negativa", grave=False, imp=2) -> str:
    return json.dumps({"motivo": "m", "simbolo": simbolo, "tipo": tipo, "direzione": direzione,
                       "grave_negativa": grave, "importanza": imp})


@pytest.fixture
async def env(fresh_db, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", "redis://x"), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        s.add(Instrument(symbol="TSLA", name="Tesla, Inc.", asset_class=AssetClass.us_equity, market="NASDAQ",
                         currency="USD"))
        v = await current_version(s)
        # (title, hours ago, stored grave_modello, grave_regola, direzione)
        for i, (title, h, gm, gr, d) in enumerate((
                ("Tesla Stock news today", 1, False, False, "neutra"),
                ("BNP Paribas cuts Tesla to Underperform", 2, True, True, "negativa"),
                ("Tesla price target raised at Jefferies", 3, False, False, "positiva"),
                ("Tesla faces SEC probe over autopilot claims", 30, True, False, "negativa"),  # older grave
                ("Tesla old quiet news", 40, False, False, "neutra"))):
            row = NewsRow(link_key=f"lk{i}", title_key=f"tk{i}", title=title, provider="yahoo",
                          published_at=NOW - timedelta(hours=h), first_seen_at=NOW - timedelta(hours=h),
                          symbols=["TSLA"], link=f"https://example.test/{i}")
            s.add(row)
            await s.flush()
            s.add(NewsClassification(news_id=row.id, version=v, model="qwen3-4b-instruct-2507", esito="ok",
                                     simbolo_modello="TSLA", simbolo="TSLA", tipo="giudizio_analisti",
                                     direzione=d, importanza=2, grave_modello=gm, grave_regola=gr, motivo="m"))
        await s.commit()
    yield sm
    await engine.dispose()


LOG = ("llama_model_loader: loaded meta data with 30 key-value pairs\n"
       "load_tensors: offloaded 41/41 layers to GPU\n"
       "load_tensors:        CUDA0 model buffer size =  8000.00 MiB\n"
       "llama_kv_cache:        CUDA0 KV buffer size =  1000.00 MiB\n"
       "llama_context:      CUDA0 compute buffer size =   500.00 MiB\n")


def http(answers: dict[str, str], seen: list[dict]):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/logs":
            return httpx.Response(200, text=LOG)
        body = json.loads(req.content)
        seen.append(body)
        title = body["messages"][-1]["content"].split("\n")[0].removeprefix("Titolo: ")
        return httpx.Response(200, json={"choices": [{"message": {"content": answers.get(title, card())}}],
                                         "timings": {"predicted_per_second": 42.0, "prompt_per_second": 900.0}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def snapshot(sm):
    async with sm() as s:
        n = await s.scalar(select(func.count()).select_from(NewsClassification))
        conn = await s.get(Connector, "local_llm")
        return n, conn.health_status, conn.last_checked_at, conn.enabled


async def test_reads_the_sample_compares_and_writes_nothing(env):
    before = await snapshot(env)
    seen: list[dict] = []
    answers = {
        "Tesla Stock news today": "<think>\n</think>\n" + card(direzione="neutra"),
        "BNP Paribas cuts Tesla to Underperform": card(grave=False),  # the rule still says grave: agrees
        "Tesla price target raised at Jefferies": card(direzione="positiva", grave=True),  # only the candidate
        "Tesla faces SEC probe over autopilot claims": "non è json",
    }
    args = build_parser().parse_args(["newsllm-valuta", "--modello", "qwen3-14b", "--n", "3", "--gravi", "5"])
    buf = io.StringIO()
    async with http(answers, seen) as h:
        code, out = await run_newsllm_valuta(args, env, h, now=NOW, out=buf)
    assert code == 0, out
    (line,) = buf.getvalue().splitlines()
    r = json.loads(line)
    assert r["token_al_secondo"] == {"generazione": 42.0, "prompt": 900.0}
    assert r["vram"] == {"model": 8000, "kv": 1000, "compute": 500, "totale": 9500, "strati": "41/41"}
    (row,) = json.loads(out)["confronto"]
    assert row["modello"] == "qwen3-14b" and row["vram_mib"] == 9500 and row["accordo_grave_pct"] == 66.7
    assert r["modello"] == "qwen3-14b"
    assert r["campione"] == {"n": 3, "gravi_in_piu": 1, "fino_a": NOW.isoformat(),
                             "versione_confronto": r["campione"]["versione_confronto"], "lette": 4}
    assert r["campione"]["versione_confronto"].endswith("|qwen3-4b-instruct-2507")
    assert [b["model"] for b in seen] == ["qwen3-14b"] * 4
    assert all(b["chat_template_kwargs"] == {"enable_thinking": False} for b in seen)
    assert r["risposte"] == {"totale": 4, "json_validi": 3, "json_validi_pct": 75.0, "errori": 1,
                             "non_raggiungibile": False}
    assert r["accordo"]["simbolo"] == {"uguali": 3, "su": 3, "pct": 100.0}
    assert r["accordo"]["direzione"]["uguali"] == 3
    assert r["accordo"]["grave_modello"]["uguali"] == 1  # BNP: stored true, candidate false; Jefferies: the opposite
    assert r["accordo"]["grave"] == {"uguali": 2, "su": 3, "pct": 66.7}
    assert r["grave"] == {"entrambi": 1, "solo_attuale": 0, "solo_candidato": 1, "nessuno": 1}
    (d,) = r["disaccordi_grave"]
    assert d["titolo"] == "Tesla price target raised at Jefferies"
    assert d["attuale"]["grave_modello"] is False and d["candidato"]["grave_modello"] is True
    assert r["errori_esempi"][0]["titolo"] == "Tesla faces SEC probe over autopilot claims"
    assert r["secondi"]["media"] is not None
    assert await snapshot(env) == before  # nothing written: no row, no connector health


async def test_fino_a_fixes_the_sample_and_unknown_model_refused(env):
    seen: list[dict] = []
    args = build_parser().parse_args(["newsllm-valuta", "--modello", "qwen3-30b-a3b-instruct-2507", "--n", "10",
                                      "--gravi", "0", "--fino-a", (NOW - timedelta(hours=2, minutes=30)).isoformat()])
    buf = io.StringIO()
    async with http({}, seen) as h:
        code, out = await run_newsllm_valuta(args, env, h, now=NOW, out=buf)
    r = json.loads(buf.getvalue())
    assert code == 0 and r["campione"]["lette"] == 3  # published before the instant: 3 h, 30 h, 40 h ago
    assert "chat_template_kwargs" not in seen[0]  # an instruct model: asked as it is
    bad = argparse.Namespace(modelli=["gpt-5"], tutti=False, n=10, gravi=0, fino_a=None)
    async with http({}, []) as h:
        code, out = await run_newsllm_valuta(bad, env, h, now=NOW, out=io.StringIO())
    assert code == 1 and "modello sconosciuto" in out


async def test_several_models_one_after_the_other_on_the_same_sample(env):
    seen: list[dict] = []
    args = build_parser().parse_args(["newsllm-valuta", "--modello", "gpt-oss-20b", "--modello",
                                      "qwen3-4b-instruct-2507", "--n", "2", "--gravi", "1"])
    buf = io.StringIO()
    async with http({}, seen) as h:
        code, out = await run_newsllm_valuta(args, env, h, now=NOW, out=buf)
    reports = [json.loads(x) for x in buf.getvalue().splitlines()]
    assert code == 0 and [r["modello"] for r in reports] == ["gpt-oss-20b", "qwen3-4b-instruct-2507"]
    assert [b["model"] for b in seen] == ["gpt-oss-20b"] * 3 + ["qwen3-4b-instruct-2507"] * 3
    assert [b["messages"][-1]["content"] for b in seen[:3]] == [b["messages"][-1]["content"] for b in seen[3:]]
    assert seen[0]["chat_template_kwargs"] == {"reasoning_effort": "low"} and seen[0]["max_tokens"] >= 1024
    assert [row["modello"] for row in json.loads(out)["confronto"]] == ["gpt-oss-20b", "qwen3-4b-instruct-2507"]
    assert build_parser().parse_args(["newsllm-valuta", "--tutti"]).tutti is True


async def test_unreachable_model_stops_with_exit_1(env):
    def handler(req):
        raise httpx.ConnectError("refused")

    args = build_parser().parse_args(["newsllm-valuta", "--modello", "qwen3-14b", "--n", "5", "--gravi", "0"])
    buf = io.StringIO()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as h:
        code, _out = await run_newsllm_valuta(args, env, h, now=NOW, out=buf)
    r = json.loads(buf.getvalue())
    assert code == 1 and r["risposte"]["non_raggiungibile"] is True and r["risposte"]["totale"] == 3
    assert r["risposte"]["json_validi_pct"] is None
