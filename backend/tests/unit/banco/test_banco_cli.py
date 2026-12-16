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

    async def no_bus(sessionmaker):
        return None

    monkeypatch.setattr(dati, "DbFonte", FakeFonte)
    monkeypatch.setattr(cli.newsllm_settings, "model_config", model_config)
    monkeypatch.setattr(cli, "_bus", no_bus)  # the GPU's bus off (tests/unit/smmesh: on)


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
    assert by_id["visione"]["candidati"] == ["qwen3-vl-8b-instruct"]
    assert by_id["trascrizione"]["candidati"] == ["whisper-large-v3-turbo", "whisper-large-v3"]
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


async def test_out_not_writable_falls_back_and_keeps_the_report(patched, tmp_path, monkeypatch, capsys):
    """The container user may not write the mounted --out: the run is not lost (the report goes to a temporary file
    and the last line still holds it), the message says where."""
    target = tmp_path / "banco.json"
    fallback_dir = tmp_path / "tmp"
    fallback_dir.mkdir()
    monkeypatch.setattr(cli.tempfile, "gettempdir", lambda: str(fallback_dir))
    real = cli.Path.write_text

    def write_text(self, *a, **k):
        if self == target:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *a, **k)

    monkeypatch.setattr(cli.Path, "write_text", write_text)
    async with http_ok() as http:
        code, line = await cli.run_modelli_valuta(
            parse("--uso", "sentiment", "--modello", "qwen3-14b", "--out", str(target)), Maker(), http, now=NOW,
            out=io.StringIO())
    assert code == 0
    rep = json.loads(line)["banco"]
    assert not target.exists()
    assert json.loads((fallback_dir / "banco.json").read_text(encoding="utf-8")) == rep
    err = capsys.readouterr().err
    assert str(target) in err and str(fallback_dir / "banco.json") in err


async def test_unreachable_model_exit_1(patched):
    def handler(req):
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        code, _ = await cli.run_modelli_valuta(parse("--uso", "sentiment", "--modello", "qwen3-14b"), Maker(), http,
                                               now=NOW, out=io.StringIO())
    assert code == 1


async def test_engine_urls_default_to_llama_swap_and_settings(patched, monkeypatch):
    """Without --asr-url the transcription goes to llama-swap (it serves the whisper models); --previsione-url wins
    over nothing (its default comes from SMT_PREVISIONE_URL in `run`)."""
    got = []

    async def esegui(ctx, scelti, modelli, emit, progress):
        got.append(ctx)
        return []

    monkeypatch.setattr(cli.banco_prove, "esegui", esegui)
    async with http_ok() as http:
        await cli.run_modelli_valuta(parse("--uso", "trascrizione", "--tutti"), Maker(), http, now=NOW)
        await cli.run_modelli_valuta(parse("--uso", "trascrizione", "--tutti", "--asr-url", "http://asr.test",
                                           "--previsione-url", "http://prev.test"), Maker(), http, now=NOW)
    assert got[0].asr_url == "http://llm.test" and got[0].previsione_url is None
    assert got[1].asr_url == "http://asr.test" and got[1].previsione_url == "http://prev.test"


def test_previsione_url_setting(monkeypatch):
    from smtrading.common.config import Settings

    monkeypatch.setenv("SMT_PREVISIONE_URL", "http://host.docker.internal:8093")
    s = Settings(database_url="x", redis_url="x", master_key="x", admin_email="x", admin_password="x")
    assert s.previsione_url == "http://host.docker.internal:8093"
    monkeypatch.delenv("SMT_PREVISIONE_URL")
    assert Settings(database_url="x", redis_url="x", master_key="x", admin_email="x", admin_password="x",
                    _env_file=None).previsione_url is None


def test_parser_gold_options():
    a = parse("--uso", "notizie", "--tutti", "--oro", "oro.json")
    assert a.oro == "oro.json" and not a.notizie_salvate
    assert parse("--uso", "notizie", "--tutti", "--notizie-salvate").notizie_salvate


async def test_gold_options_reach_the_context(patched, monkeypatch):
    seen = {}

    async def esegui(ctx, scelti, modelli, emit=None, progress=None):
        seen.update(oro=ctx.oro, salvate=ctx.notizie_salvate)
        return []

    monkeypatch.setattr(cli.banco_prove, "esegui", esegui)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as http:
        code, _ = await cli.run_modelli_valuta(parse("--uso", "notizie", "--tutti", "--oro", "o.json",
                                                     "--notizie-salvate"), Maker(), http, now=NOW, out=io.StringIO())
    assert code == 0 and seen == {"oro": "o.json", "salvate": True}


def test_modelli_coppie_prepares_blind_sheets_and_counts(tmp_path):
    from smtrading.banco.rapporto import Caso, Risultato

    righe = [Risultato(uso="podcast", modello=m, casi=[Caso("p1", 100, 1, True, uscita=f"testo {m}")]).as_dict()
             for m in ("a", "b")]
    rep = tmp_path / "r.json"
    rep.write_text(json.dumps({"usi": {"podcast": {"righe": righe}}}), encoding="utf-8")
    fogli, chiave = tmp_path / "f.json", tmp_path / "k.json"
    args = cli.build_parser().parse_args(["modelli-coppie", "--rapporto", str(rep), "--uso", "podcast",
                                          "--fogli", str(fogli), "--chiave", str(chiave)])
    code, out = cli.run_modelli_coppie(args)
    assert code == 0 and json.loads(out)["coppie"] == 1
    f = json.loads(fogli.read_text(encoding="utf-8"))
    assert "a" not in json.dumps(f["coppie"][0]["id"]) and "modello" not in f["coppie"][0]
    k = json.loads(chiave.read_text(encoding="utf-8"))
    cid = f["coppie"][0]["id"]
    verdetti = tmp_path / "v.json"
    verdetti.write_text(json.dumps({cid: "A"}), encoding="utf-8")
    args = cli.build_parser().parse_args(["modelli-coppie", "--chiave", str(chiave), "--verdetti", str(verdetti)])
    code, out = cli.run_modelli_coppie(args)
    assert code == 0 and json.loads(out)["coppie"][k[cid]["A"]]["vinte"] == 1
    bad = cli.build_parser().parse_args(["modelli-coppie", "--chiave", str(chiave)])
    assert cli.run_modelli_coppie(bad)[0] == 1


async def test_the_bench_holds_the_whole_card_and_stops_when_another_bench_does(patched, monkeypatch):
    """`modelli-valuta` and `newsllm-valuta` run inside the regista's exclusive lease («banco in corso»: the jobs skip
    their round or wait); a second bench exits 1 with the reason, touching nothing."""
    import contextlib

    from smtrading.newsllm import regista

    taken = []

    @contextlib.asynccontextmanager
    async def free(redis, chi, **kw):
        taken.append((redis, chi))
        yield

    monkeypatch.setattr(regista, "banco_esclusivo", free)
    redis = object()
    async with http_ok() as http:
        code, _ = await cli.run_modelli_valuta(parse("--uso", "sentiment", "--modello", "qwen3-14b"), Maker(), http,
                                               now=NOW, out=io.StringIO(), redis=redis)
    assert code == 0 and taken == [(redis, "modelli-valuta")]

    @contextlib.asynccontextmanager
    async def busy(redis, chi, **kw):
        raise regista.BancoOccupato("un altro banco di prova è in corso (newsllm-valuta, dalle ?)")
        yield

    monkeypatch.setattr(regista, "banco_esclusivo", busy)
    maker = Maker()
    async with http_ok() as http:
        code, line = await cli.run_modelli_valuta(parse("--uso", "sentiment", "--modello", "qwen3-14b"), maker, http,
                                                  now=NOW, out=io.StringIO(), redis=redis)
        assert code == 1 and "altro banco" in json.loads(line)["error"] and not maker.sessions
        args = cli.build_parser().parse_args(["newsllm-valuta", "--modello", "qwen3-14b"])
        code, line = await cli.run_newsllm_valuta(args, maker, http, now=NOW, out=io.StringIO(), redis=redis)
        assert code == 1 and "altro banco" in json.loads(line)["error"]
