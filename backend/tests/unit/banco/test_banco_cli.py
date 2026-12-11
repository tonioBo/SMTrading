"""`python -m smtrading.cli modelli-valuta`: the wiring of the «banco di prova» (fake session, fake model server);
`newsllm-valuta` keeps its own command."""

import io
import json
from datetime import UTC, datetime

import httpx
import pytest

from smtrading import cli
from smtrading.banco import dati, usi

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


class Session:
    """Read-only by construction: any write fails the test; the rollback is recorded."""

    def __init__(self):
        self.rolled_back = False

    def add(self, *a, **k):
        raise AssertionError("il banco non scrive")

    async def commit(self):
        raise AssertionError("il banco non scrive")

    async def flush(self):
        raise AssertionError("il banco non scrive")

    async def rollback(self):
        self.rolled_back = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class Maker:
    def __init__(self):
        self.sessions: list[Session] = []

    def __call__(self):
        s = Session()
        self.sessions.append(s)
        return s


class FakeFonte:
    def __init__(self, session):
        self.session = session

    async def notizie(self, fino_a, n):
        return []

    async def barre(self, simbolo, fino_a, giorni):
        return []

    async def notizie_classificate(self, http, modello, n, fino_a):
        raise AssertionError("non chiesto")


@pytest.fixture
def patched(monkeypatch):
    async def model_config(session):
        return "http://llm.test", "qwen3-4b-instruct-2507", 60.0

    monkeypatch.setattr(dati, "DbFonte", FakeFonte)
    monkeypatch.setattr(cli.newsllm_settings, "model_config", model_config)


def http_ok():
    def handler(req):
        if req.url.path == "/logs":
            return httpx.Response(200, text="")
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"umore": "neutro", "ironico": False})}}]})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def parse(*argv):
    return cli.build_parser().parse_args(["modelli-valuta", *argv])


def test_parser():
    a = parse("--uso", "sentiment", "--uso", "rumor", "--modello", "qwen3-14b", "--n", "5",
              "--fino-a", "2026-12-11T08:00:00", "--out", "x.json", "--asr-url", "http://asr", "--simbolo", "SPY")
    assert a.usi == ["sentiment", "rumor"] and a.modelli == ["qwen3-14b"] and a.n == 5
    assert a.fino_a == datetime(2026, 12, 11, 8, 0, tzinfo=UTC) and a.out == "x.json"
    assert a.asr_url == "http://asr" and a.simboli == ["SPY"]
    assert parse("--elenco").elenco
    assert parse("--tutti-gli-usi", "--tutti").tutti_gli_usi
    with pytest.raises(SystemExit):
        parse("--uso", "sentiment", "--tutti-gli-usi", "--tutti")
    # newsllm-valuta unchanged
    v = cli.build_parser().parse_args(["newsllm-valuta", "--tutti", "--n", "10"])
    assert v.tutti and v.n == 10 and v.gravi == 50


async def test_elenco_lists_uses_kinds_and_candidates(patched):
    async with http_ok() as http:
        code, line = await cli.run_modelli_valuta(parse("--elenco"), Maker(), http, now=NOW)
    assert code == 0
    out = json.loads(line)
    by_id = {u["id"]: u for u in out["usi"]}
    assert set(by_id) == {u.id for u in usi.USI}
    assert by_id["sentiment"]["tipo"] == "llm" and "qwen3-14b" in by_id["sentiment"]["candidati"]
    assert by_id["simili"]["candidati"] == usi.candidati("embedding")
    assert by_id["visione"]["candidati"] == []
    assert by_id["sentiment"]["idee"] == [9, 38]
    assert set(out["non_coperti"]) == {str(i) for i in usi.NON_COPERTI}


async def test_unknown_use_or_model(patched):
    async with http_ok() as http:
        code, line = await cli.run_modelli_valuta(parse("--uso", "oroscopo", "--tutti"), Maker(), http, now=NOW)
        assert code == 1 and "oroscopo" in json.loads(line)["error"]
        code, line = await cli.run_modelli_valuta(parse("--uso", "sentiment", "--modello", "gpt-9"), Maker(), http,
                                                  now=NOW)
        assert code == 1 and "gpt-9" in json.loads(line)["error"]
        code, line = await cli.run_modelli_valuta(parse("--uso", "sentiment"), Maker(), http, now=NOW)
        assert code == 1


async def test_run_prints_lines_writes_the_report_and_rolls_back(patched, tmp_path):
    maker, out = Maker(), io.StringIO()
    target = tmp_path / "banco.json"
    async with http_ok() as http:
        code, line = await cli.run_modelli_valuta(
            parse("--uso", "sentiment", "--uso", "trascrizione", "--modello", "qwen3-14b", "--modello",
                  "whisper-large-v3-turbo", "--out", str(target)), maker, http, now=NOW, out=out)
    assert code == 0
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [(x["uso"], x["modello"], x["stato"]) for x in lines] == [
        ("sentiment", "qwen3-14b", "ok"), ("trascrizione", "whisper-large-v3-turbo", "non disponibile")]
    rep = json.loads(line)["banco"]
    assert rep["fino_a"] == NOW.isoformat()
    assert rep["usi"]["sentiment"]["consigliato"]["modello"] in ("qwen3-14b", None)
    assert json.loads(target.read_text(encoding="utf-8")) == rep
    assert maker.sessions and all(s.rolled_back for s in maker.sessions)


async def test_unreachable_model_exit_1(patched):
    def handler(req):
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        code, _ = await cli.run_modelli_valuta(parse("--uso", "sentiment", "--modello", "qwen3-14b"), Maker(), http,
                                               now=NOW, out=io.StringIO())
    assert code == 1
