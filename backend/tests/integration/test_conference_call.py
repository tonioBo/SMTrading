"""Uso n. 8, the worker job and its store: nothing while off or without a chosen model (never another job's model),
audio waits for the speech-to-text server, a transcript is kept even when the summary fails, the SEC source only
when switched on, and the read functions for the agents and for uso n. 7."""

import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.common.errors import SMTError
from smtrading.conferencecall import fonti, servizio
from smtrading.conferencecall import settings as cc_settings
from smtrading.conferencecall.job import ConferenceCallJob
from smtrading.conferencecall.models import ConferenceCall
from smtrading.connectors.models import Connector
from smtrading.datasources import gateway
from smtrading.newsllm import settings as llm_settings
from smtrading.storico.dati_models import CalendarEventRow

NOW = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
TRANSCRIPT = ("Operator: Good morning and welcome to Acme's third quarter call.\n\n"
              "CEO: Revenue for the quarter was $3.2 billion, up 12% year over year.\n\n"
              "Analyst: What about tariffs?\n\nCEO: Tariffs remain a headwind for the second half.")
CARD = {"sintesi": "Buon trimestre.", "guidance": [],
        "numeri": [{"voce": "Ricavi", "valore": "3,2 miliardi $",
                    "citazione": "Revenue for the quarter was $3.2 billion"},
                   {"voce": "EPS", "valore": "1,05 $", "citazione": "EPS was $1.05 for the quarter"}],
        "tono": {"giudizio": "fiducioso", "perche": "Sicuri"},
        "domande_analisti": [{"tema": "Dazi", "risposta_in_breve": "Un freno"}], "rischi": ["Dazi"]}
SEC_TRANSCRIPT = b"<p>Q3 Earnings Call Transcript</p><p>Operator: Good day.</p><p>CEO: Revenue was $3.2 billion.</p>"


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", redis_url), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    await redis.flushdb()
    calls: dict[str, list] = {"llm": [], "asr": [], "web": [], "sec": []}
    replies: list = []
    flags = {"asr_down": False, "llm_down": False}

    def handler(req: httpx.Request) -> httpx.Response:
        host, path = req.url.host, req.url.path
        if host == "host.docker.internal":
            if flags["llm_down"]:
                raise httpx.ConnectError("refused")
            if path == "/v1/chat/completions":
                calls["llm"].append(json.loads(req.content))
                r = replies.pop(0) if replies else json.dumps(CARD)
                return httpx.Response(200, json={"choices": [{"message": {"content": r}}]})
            return httpx.Response(200, json={"running": []})
        if host == "asr.test":
            if flags["asr_down"]:
                raise httpx.ConnectError("refused")
            if path == "/v1/audio/transcriptions":
                calls["asr"].append(req.content)
                return httpx.Response(200, json={"text": TRANSCRIPT})
            return httpx.Response(200, json={"status": "ok"})
        if host == "ir.example.com":
            calls["web"].append(path)
            if path.endswith(".mp3"):
                return httpx.Response(200, content=b"ID3fakeaudio", headers={"content-type": "audio/mpeg"})
            if path.endswith(".htm"):
                return httpx.Response(200, content=f"<p>{TRANSCRIPT}</p>".encode(), headers={"content-type": "text/html"})
            return httpx.Response(404)
        if host in ("www.sec.gov", "data.sec.gov"):
            calls["sec"].append(path)
            if path == "/files/company_tickers.json":
                return httpx.Response(200, json={"0": {"cik_str": 1234, "ticker": "ACME", "title": "Acme Corp"}})
            if path == "/submissions/CIK0000001234.json":
                return httpx.Response(200, json={"cik": "1234", "filings": {"recent": {
                    "form": ["8-K"], "filingDate": ["2026-12-09"], "reportDate": ["2026-12-09"],
                    "accessionNumber": ["0001234-26-000123"], "primaryDocument": ["acme-8k.htm"],
                    "items": ["2.02,9.01"], "primaryDocDescription": ["8-K"]}}})
            if path.endswith("/index.json"):
                return httpx.Response(200, json={"directory": {"item": [{"name": "acme-8k.htm"},
                                                                        {"name": "ex992.htm"}]}})
            if path.endswith("/ex992.htm"):
                return httpx.Response(200, content=SEC_TRANSCRIPT, headers={"content-type": "text/html"})
            return httpx.Response(404)
        raise AssertionError(f"unexpected host {host}")

    monkeypatch.setattr(gateway, "client_factory", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    async def resolve(host):
        return ["93.184.216.34"]

    monkeypatch.setattr(fonti, "_resolve", resolve)
    async with sm() as s:
        (await s.get(Connector, "local_llm")).enabled = True
        await s.commit()

    class Env:
        pass

    e = Env()
    e.sm, e.redis, e.calls, e.replies, e.flags = sm, redis, calls, replies, flags
    yield e
    await redis.aclose()
    await engine.dispose()


async def turn_on(env, *, model="qwen3-14b", asr=True, **fonti_on):
    async with env.sm() as s:
        await llm_settings.save_switches(s, {"conference_call": True})
        if model:
            await llm_settings.save_models(s, {"conference_call": model})
        if asr:
            await cc_settings.save_asr(s, {"base_url": "http://asr.test:9000", "model": "whisper-large-v3-turbo"})
        if fonti_on:
            await cc_settings.save_fonti(s, fonti_on)
        await s.commit()


async def ask(env, **kw) -> int:
    async with env.sm() as s:
        row, _new = await servizio.richiedi(s, **{"symbol": "ACME", "fonte": "manuale", "richiesta_da": "test",
                                                  **kw})
        await s.commit()
        return row.id


async def row(env, rid) -> ConferenceCall:
    async with env.sm() as s:
        return await s.get(ConferenceCall, rid)


async def state(env) -> dict:
    async with env.sm() as s:
        return await cc_settings.load_state(s)


def job(env, now=NOW) -> ConferenceCallJob:
    return ConferenceCallJob(env.sm, env.redis, clock=lambda: now)


async def test_off_does_nothing(env):
    async with env.sm() as s:
        sw = await llm_settings.load_switches(s)
        models = await llm_settings.load_models(s)
        assert sw["conference_call"] is False
        assert models["conference_call"] is None and models["classificazione"] == "qwen3-4b-instruct-2507"
        assert await cc_settings.load_fonti(s) == {"sec_edgar": False, "richieste_agenti": False}
        assert (await cc_settings.load_asr(s)).base_url is None
    rid = await ask(env, testo=TRANSCRIPT)
    assert await job(env).tick() is None
    assert (await state(env))["stato"] == "spento"
    assert (await row(env, rid)).stato == "in_coda" and env.calls["llm"] == [] and env.calls["asr"] == []


async def test_master_off_does_nothing(env):
    await turn_on(env)
    async with env.sm() as s:
        await llm_settings.save_switches(s, {"modello": False})
        await s.commit()
    await ask(env, testo=TRANSCRIPT)
    assert await job(env).tick() is None and env.calls["llm"] == []


async def test_no_model_chosen_never_uses_another_jobs_model(env):
    await turn_on(env, model=None)
    async with env.sm() as s:
        await llm_settings.save_models(s, {"classificazione": "qwen3-14b"})
        await s.commit()
    rid = await ask(env, testo=TRANSCRIPT)
    assert await job(env).tick() is None
    assert (await state(env))["stato"] == "modello_non_scelto"
    assert (await row(env, rid)).stato == "in_coda" and env.calls["llm"] == []
    async with env.sm() as s:
        with pytest.raises(SMTError):  # integrazione/usi-4-9: one error for every UNSET job (reason NO_MODEL)
            await llm_settings.prepare(s, "conference_call")


async def test_text_becomes_a_verified_card(env):
    await turn_on(env)
    rid = await ask(env, testo=TRANSCRIPT, periodo="2026-Q3", data_call=date(2026, 12, 9))
    out = await job(env).tick()
    assert out == {"elaborata": rid, "esito": "pronta"}
    r = await row(env, rid)
    assert r.stato == "pronta" and r.modello_llm == "qwen3-14b" and r.trascrizione_da == "testo"
    assert r.scheda["numeri_verificati"] == 1 and r.scheda["numeri_totali"] == 2
    assert [n["verificato"] for n in r.scheda["numeri"]] == [True, False]
    assert env.calls["llm"][0]["model"] == "qwen3-14b" and env.calls["asr"] == []
    st = await state(env)
    assert st["stato"] == "attivo" and st["ultima_call"]["esito"] == "pronta" and st["in_coda"] == 0
    # nothing more to do
    assert await job(env).tick() == {}


async def test_audio_waits_for_asr_and_text_goes_first(env):
    await turn_on(env, asr=False)
    audio = await ask(env, audio_url="https://ir.example.com/q3.mp3")
    text = await ask(env, testo=TRANSCRIPT + " ")
    await job(env).tick()
    assert (await row(env, audio)).stato == "in_coda" and (await row(env, text)).stato == "pronta"
    assert (await state(env))["asr"]["disponibile"] is False and env.calls["web"] == []
    async with env.sm() as s:
        await cc_settings.save_asr(s, {"base_url": "http://asr.test:9000"})
        await s.commit()
    await job(env).tick()
    r = await row(env, audio)
    assert r.stato == "pronta" and r.trascrizione == TRANSCRIPT and r.trascrizione_da == "asr"
    assert r.modello_asr == "whisper-large-v3-turbo" and b"ID3fakeaudio" in env.calls["asr"][0]


async def test_asr_down_is_not_an_attempt(env):
    await turn_on(env)
    env.flags["asr_down"] = True
    rid = await ask(env, audio_url="https://ir.example.com/q3.mp3")
    await job(env).tick()
    r = await row(env, rid)
    assert r.stato == "in_coda" and r.tentativi == 0 and env.calls["llm"] == []


async def test_transcript_kept_when_summary_fails_then_gives_up(env):
    await turn_on(env)
    rid = await ask(env, testo_url="https://ir.example.com/transcript.htm")
    env.replies.extend(["non json"] * 3)
    await job(env).tick()
    r = await row(env, rid)
    assert r.stato == "in_coda" and r.tentativi == 1 and "Revenue for the quarter" in r.trascrizione
    await job(env).tick()
    await job(env).tick()
    r = await row(env, rid)
    assert r.stato == "errore" and r.tentativi == 3 and r.errore
    assert env.calls["web"] == ["/transcript.htm"]  # downloaded once


async def test_llm_down_is_not_an_attempt(env):
    await turn_on(env)
    env.flags["llm_down"] = True
    rid = await ask(env, testo=TRANSCRIPT)
    await job(env).tick()
    assert (await row(env, rid)).tentativi == 0 and (await row(env, rid)).stato == "in_coda"
    assert (await state(env))["pausa_fino"] == (NOW + timedelta(minutes=10)).isoformat()
    env.flags["llm_down"] = False
    await job(env, NOW + timedelta(minutes=2)).tick()  # paused: the PC is not asked again at once
    assert env.calls["llm"] == [] and (await row(env, rid)).stato == "in_coda"
    await job(env, NOW + timedelta(minutes=11)).tick()
    assert (await row(env, rid)).stato == "pronta" and (await state(env))["pausa_fino"] is None


async def test_refused_url_is_an_error_at_once(env, monkeypatch):
    await turn_on(env)

    async def private(host):
        return ["192.168.1.10"]

    monkeypatch.setattr(fonti, "_resolve", private)
    rid = await ask(env, audio_url="https://ir.example.com/q3.mp3")
    await job(env).tick()
    r = await row(env, rid)
    assert r.stato == "errore" and "rete locale" in r.errore and env.calls["web"] == []


async def test_request_validation_and_dedup(env):
    async with env.sm() as s:
        with pytest.raises(servizio.RichiestaNonValida):
            await servizio.richiedi(s, symbol="ACME", fonte="manuale", audio_url="http://ir.example.com/a.mp3")
        with pytest.raises(servizio.RichiestaNonValida):
            await servizio.richiedi(s, symbol="ACME", fonte="manuale")
        with pytest.raises(servizio.RichiestaNonValida):
            await servizio.richiedi(s, symbol="ACME", fonte="manuale", testo="a", audio_url="https://x.com/a")
        with pytest.raises(servizio.RichiestaNonValida):
            await servizio.richiedi(s, symbol="", fonte="manuale", testo="a")
        a, new_a = await servizio.richiedi(s, symbol="acme", fonte="manuale", audio_url="https://x.com/a.mp3")
        b, new_b = await servizio.richiedi(s, symbol="ACME", fonte="agente", audio_url="https://x.com/a.mp3")
        assert a.id == b.id and new_a and not new_b and a.symbol == "ACME"


async def test_sec_source_only_when_on(env):
    async with env.sm() as s:
        s.add(CalendarEventRow(event_key="e1", source="nasdaq", kind="earnings", symbol="ACME",
                               title="Acme earnings", event_date=date(2026, 12, 9)))
        s.add(CalendarEventRow(event_key="e2", source="nasdaq", kind="earnings", symbol="OLD",
                               title="Old earnings", event_date=date(2026, 11, 1)))
        await s.commit()
    await turn_on(env)
    await job(env).tick()
    assert env.calls["sec"] == []
    await turn_on(env, sec_edgar=True)
    await job(env).tick()
    async with env.sm() as s:
        rows = (await s.scalars(select(ConferenceCall))).all()
    assert len(rows) == 1 and rows[0].fonte == "sec_edgar" and rows[0].symbol == "ACME"
    assert rows[0].origine_url.endswith("/ex992.htm") and rows[0].stato == "pronta"
    n = len(env.calls["sec"])
    await job(env, NOW + timedelta(minutes=10)).tick()  # once an hour
    assert len(env.calls["sec"]) == n
    await job(env, NOW + timedelta(hours=1, minutes=1)).tick()
    async with env.sm() as s:
        assert len((await s.scalars(select(ConferenceCall))).all()) == 1  # the same exhibit is not queued again


async def test_read_functions_for_agents_and_uso7(env):
    await turn_on(env)
    first = await ask(env, testo=TRANSCRIPT, periodo="2026-Q2")
    await job(env).tick()
    second = await ask(env, audio_url="https://ir.example.com/q3.mp3", periodo="2026-Q3")
    async with env.sm() as s:
        out = await servizio.scheda_di(s, "acme")
        assert out["symbol"] == "ACME" and out["summary"]["period"] == "2026-Q2"
        assert out["summary"]["card"]["numeri_verificati"] == 1 and out["pending"][0]["id"] == second
        assert out["summary"]["id"] == first and "transcript" not in out["summary"]
        assert (await servizio.scheda_di(s, "ACME", periodo="2026-Q3"))["summary"] is None
        assert (await servizio.scheda_di(s, "NONE"))["summary"] is None
        tr = await servizio.trascrizioni(s, "ACME")
        assert [t.id for t in tr] == [first] and tr[0].testo == TRANSCRIPT and tr[0].periodo == "2026-Q2"
        assert (await servizio.trascrizione(s, first)).scheda["sintesi"] == "Buon trimestre."
        assert await servizio.trascrizione(s, second) is None  # not transcribed yet


async def test_cli_file_is_transcribed_now_and_text_file_queued(env, tmp_path):
    import argparse

    from smtrading.conferencecall import cli

    audio = tmp_path / "acme-q3.mp3"
    audio.write_bytes(b"ID3fakeaudio")
    text = tmp_path / "acme.htm"
    text.write_text(f"<p>{TRANSCRIPT}</p>")

    def args(**kw):
        base = {"simbolo": "acme", "file": None, "audio_url": None, "testo_url": None, "testo_file": None,
                "periodo": "2026-Q3", "data": date(2026, 12, 9)}
        return argparse.Namespace(**{**base, **kw})

    async with gateway.client_factory() as http:
        code, out = await cli.run(args(file=str(audio)), env.sm, http)
        assert code == 1 and "non configurato" in json.loads(out)["errore"]  # no ASR yet: nothing queued
        async with env.sm() as s:
            await cc_settings.save_asr(s, {"base_url": "http://asr.test:9000"})
            await s.commit()
        code, out = await cli.run(args(file=str(audio)), env.sm, http)
        assert code == 0, out
        got = json.loads(out)
        assert got["nuova"] is True and got["trascritta"] is True and env.calls["asr"]
        r = await row(env, got["id"])
        assert r.ingresso == "file" and r.trascrizione_da == "asr" and r.trascrizione == TRANSCRIPT
        code, out = await cli.run(args(testo_file=str(text)), env.sm, http)
        assert code == 0 and json.loads(out)["nuova"] is False  # the same transcript: already queued
        code, out = await cli.run(args(testo_file=str(tmp_path / "missing.txt")), env.sm, http)
        assert code == 1 and "non trovato" in json.loads(out)["errore"]
