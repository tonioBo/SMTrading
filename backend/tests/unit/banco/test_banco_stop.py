"""Early stop «fuori range» of the «banco di prova»: after the first K cases of an LLM use × model, too slow (median
of cases 2..K above the use's limit) or too poor (mean score below 40) stops that pair as «fermato». The model's
latency is injected (a fake LocalLlm returns the seconds), nothing sleeps and nothing real is called."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from smtrading import cli
from smtrading.banco import coppie, dati, prove, usi
from smtrading.banco.motori import Contesto
from smtrading.banco.rapporto import FERMATO, consigliato, rapporto, tabella
from smtrading.newsllm.client import LlmUnavailable

FINO_A = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
SENTIMENT = usi.casi("sentiment")["casi"]


def risposta_giusta(body) -> str:
    text = body["messages"][-1]["content"]
    for c in SENTIMENT:
        if c["testo"] in text:
            return json.dumps(c["atteso"])
    return "{}"


class FakeLlm:
    """LocalLlm with injected latency: `secondi(i)` is the i-th call's duration (0-based), `risposta(body)` the text."""

    secondi = staticmethod(lambda i: 0.5)
    risposta = staticmethod(risposta_giusta)
    chiamate = 0

    def __init__(self, cfg, http):
        pass

    async def chat_timed(self, body):
        i = FakeLlm.chiamate
        FakeLlm.chiamate += 1
        return FakeLlm.risposta(body), FakeLlm.secondi(i), {"predicted_per_second": 30.0}

    async def vram_mib(self):
        return None


@pytest.fixture
def llm(monkeypatch):
    FakeLlm.secondi = staticmethod(lambda i: 0.5)
    FakeLlm.risposta = staticmethod(risposta_giusta)
    FakeLlm.chiamate = 0
    monkeypatch.setattr(prove, "LocalLlm", FakeLlm)
    return FakeLlm


def ctx(http, **kw) -> Contesto:
    return Contesto(http=http, llm_url="http://llm.test", fonte=None, fino_a=FINO_A, **kw)


async def misura(uso="sentiment", **kw) -> dict:
    async with httpx.AsyncClient() as http:
        return (await prove.prova(ctx(http, **kw), usi.uso(uso), "qwen3-14b")).as_dict()


def test_one_table_of_limits_for_the_llm_uses_only():
    assert usi.STOP_DOPO == 8 and usi.STOP_PUNTEGGIO_MIN == 40.0
    assert usi.STOP_SECONDI["notizie"] == 30 and usi.STOP_SECONDI["sentiment"] == 2
    assert usi.STOP_SECONDI["podcast"] == 15 and usi.STOP_SECONDI["chat"] == 10
    llm_usi = {u.id for u in usi.USI if u.tipo == "llm"}
    assert set(usi.STOP_SECONDI) == llm_usi
    assert not {"voce", "trascrizione", "visione", "simili", "previsione"} & set(usi.STOP_SECONDI)


async def test_slow_model_is_stopped_after_k_cases(llm):
    llm.secondi = staticmethod(lambda i: 19.8)
    d = await misura(stop_dopo=8)
    assert d["stato"] == FERMATO
    assert d["motivo"] == "fuori range: 19,8 s per caso (limite 2 s) sui primi 8 casi"
    assert d["casi"] == 8 and len(d["dettaglio"]) == 8 and llm.chiamate == 8
    assert d["secondi"]["mediana"] == 19.8
    assert d["punteggio"] == 100.0  # the partial mean, visible


async def test_poor_model_is_stopped_after_k_cases(llm):
    llm.risposta = staticmethod(lambda body: "{}")
    d = await misura(stop_dopo=8)
    assert d["stato"] == FERMATO
    assert d["motivo"] == "fuori range: punteggio 0 (minimo 40) sui primi 8 casi"
    assert d["casi"] == 8 and d["punteggio"] == 0.0


async def test_slow_and_poor_both_said(llm):
    llm.secondi = staticmethod(lambda i: 5.0)
    llm.risposta = staticmethod(lambda body: "{}")
    d = await misura(stop_dopo=8)
    assert d["motivo"] == "fuori range: 5 s per caso (limite 2 s) e punteggio 0 (minimo 40) sui primi 8 casi"


async def test_within_range_runs_to_the_end(llm):
    llm.secondi = staticmethod(lambda i: 1.9)
    d = await misura(stop_dopo=8)
    assert d["stato"] == "ok" and d["motivo"] is None
    assert d["casi"] == len(SENTIMENT) > 8


async def test_the_first_call_loading_the_model_is_not_counted(llm):
    llm.secondi = staticmethod(lambda i: 120.0 if i == 0 else 1.0)
    d = await misura(stop_dopo=8)
    assert d["stato"] == "ok" and d["casi"] == len(SENTIMENT)


async def test_the_median_of_cases_2_to_k(llm):
    llm.secondi = staticmethod(lambda i: 1.0 if i in (0, 1, 2) else 3.0)  # cases 2..8: 1, 1, 3, 3, 3, 3, 3
    d = await misura(stop_dopo=8)
    assert d["stato"] == FERMATO and d["motivo"].startswith("fuori range: 3 s per caso")


async def test_off_by_default_in_the_library_and_with_senza_stop(llm):
    llm.secondi = staticmethod(lambda i: 30.0)
    d = await misura()
    assert d["stato"] == "ok" and d["casi"] == len(SENTIMENT)


async def test_k_can_be_changed(llm):
    llm.secondi = staticmethod(lambda i: 30.0)
    d = await misura(stop_dopo=3)
    assert d["stato"] == FERMATO and d["casi"] == 3 and "sui primi 3 casi" in d["motivo"]


async def test_uses_without_a_limit_are_not_stopped(llm, monkeypatch):
    monkeypatch.delitem(usi.STOP_SECONDI, "sentiment")
    llm.secondi = staticmethod(lambda i: 30.0)
    llm.risposta = staticmethod(lambda body: "{}")
    d = await misura(stop_dopo=8)
    assert d["stato"] == "ok" and d["casi"] == len(SENTIMENT)


async def test_the_run_goes_on_with_the_next_use_and_model(llm):
    llm.secondi = staticmethod(lambda i: 30.0)
    async with httpx.AsyncClient() as http:
        rows = await prove.esegui(ctx(http, stop_dopo=8), [usi.uso("sentiment"), usi.uso("rumor")],
                                  ["qwen3-14b", "qwen3-4b-instruct-2507"])
    assert [(r["modello"], r["uso"], r["stato"]) for r in rows] == [
        ("qwen3-14b", "sentiment", FERMATO), ("qwen3-14b", "rumor", FERMATO),
        ("qwen3-4b-instruct-2507", "sentiment", FERMATO), ("qwen3-4b-instruct-2507", "rumor", FERMATO)]
    assert all(r["casi"] == 8 for r in rows)


# -- notizie (the gold set, its own loop) ----------------------------------------------------------------------------


def voce(i):
    """The gold file's shape (as in test_banco_oro)."""
    return {"news_id": i, "titolo": f"Eni raises its dividend {i}", "sommario": None,
            "pubblicata": "2026-12-01T10:00:00Z", "fonte": "x", "provider": "alpaca", "etichette_fonte": [],
            "etichette": {"simbolo": "ENI.MI", "titoli": [], "tipo": "dividendi", "direzione": "positiva",
                          "grave_negativa": False, "importanza": 2},
            "ambiguo": False, "nota": "nota"}


class FonteOro:
    def __init__(self, secondi):
        self.secondi = secondi
        self.lette = 0

    async def leggi_notizia(self, src, v):
        self.lette += 1
        e = v["etichette"]
        return SimpleNamespace(ok=True, seconds=self.secondi(self.lette), simbolo_modello=e["simbolo"],
                               simbolo=e["simbolo"], tipo=e["tipo"], direzione=e["direzione"],
                               importanza=e["importanza"], grave_modello=False, grave_regola=False, tok_s=20.0,
                               prompt_tok_s=500.0, errore=None, motivo="m")

    async def schede_salvate(self, ids):
        return {}


async def leggi_oro(tmp_path, secondi) -> tuple[dict, FonteOro]:
    path = tmp_path / "oro.json"
    path.write_text(json.dumps({"versione": "t", "voci": [voce(i) for i in range(1, 21)]}), encoding="utf-8")
    fonte = FonteOro(secondi)
    async with httpx.AsyncClient() as http:
        c = Contesto(http=http, llm_url="http://llm.test", fonte=fonte, fino_a=FINO_A, oro=str(path), stop_dopo=8)
        return (await prove.prova(c, usi.uso("notizie"), "lfm2.5-24b-a2b")).as_dict(), fonte


async def test_notizie_slow_model_is_stopped(tmp_path, llm):
    d, fonte = await leggi_oro(tmp_path, lambda n: 60.0 if n == 1 else 35.4)
    assert fonte.lette == 8
    assert d["stato"] == FERMATO and d["casi"] == 8 and d["punteggio"] == 100.0
    assert d["motivo"] == "fuori range: 35,4 s per caso (limite 30 s) sui primi 8 casi"
    assert d["secondi"]["mediana"] == 35.4 and len(d["dettaglio"]) == 8


async def test_notizie_fast_model_reads_every_item(tmp_path, llm):
    d, fonte = await leggi_oro(tmp_path, lambda n: 60.0 if n == 1 else 1.0)
    assert fonte.lette == 20 and d["stato"] == "ok" and d["casi"] == 20


async def test_unreachable_still_wins_over_the_stop(llm):
    async def giu(body):
        raise LlmUnavailable("connessione rifiutata")

    llm.chat_timed = lambda self, body: giu(body)
    d = await misura(stop_dopo=8)
    assert d["stato"] == "non raggiungibile"


# -- report, consigliato, pairs ---------------------------------------------------------------------------------------


def riga(modello, stato="ok", punteggio=80.0, vel=1.0, motivo=None):
    return {"uso": "sentiment", "modello": modello, "stato": stato, "motivo": motivo, "punteggio": punteggio,
            "intervallo_95": None, "casi": 8, "secondi": {"primo": vel, "mediana": vel}, "velocita": vel,
            "token_al_secondo": None, "vram_mib": None, "json_validi_pct": 100.0, "dettaglio": [
                {"id": "s1", "punteggio": punteggio, "secondi": vel, "uscita": "x"}]}


def test_consigliato_ignores_fermato_and_lists_it():
    u = usi.uso("sentiment")
    fermo = riga("veloce-ma-fermo", FERMATO, 99.0, 0.1, "fuori range: punteggio 31 sui primi 8 casi (minimo 40)")
    righe = [fermo, riga("buono", punteggio=80.0, vel=1.0)]
    assert consigliato(u, righe)["modello"] == "buono"
    solo = consigliato(u, [fermo])
    assert solo["modello"] is None and "veloce-ma-fermo" in solo["motivo"] and "fermati" in solo["motivo"]
    rep = rapporto(righe, fino_a=FINO_A, n=None)
    assert rep["usi"]["sentiment"]["righe"][0]["stato"] == FERMATO
    txt = tabella(rep)
    assert "veloce-ma-fermo: fuori range: punteggio 31" in txt and "fermato" in txt


def test_modelli_coppie_skips_fermato():
    rep = {"usi": {"riassunti": {"righe": [
        {**riga("a"), "uso": "riassunti"}, {**riga("b"), "uso": "riassunti"},
        {**riga("c", FERMATO), "uso": "riassunti"}]}}}
    _, chiave = coppie.prepara(rep, "riassunti")
    assert {m for k in chiave.values() for m in k.values()} == {"a", "b"}


# -- the CLI -----------------------------------------------------------------------------------------------------


def parse(*argv):
    return cli.build_parser().parse_args(["modelli-valuta", "--uso", "sentiment", "--modello", "qwen3-14b", *argv])


def test_cli_options():
    assert parse().stop_dopo == 8 and not parse().senza_stop
    assert parse("--stop-dopo", "5").stop_dopo == 5
    assert parse("--senza-stop").senza_stop


class FakeFonte:
    def __init__(self, session):
        pass


@pytest.mark.parametrize(("argv", "atteso"), [((), 8), (("--stop-dopo", "4"), 4), (("--senza-stop",), None)])
async def test_cli_passes_the_stop_to_the_context(monkeypatch, argv, atteso):
    seen = {}

    async def model_config(session):
        return "http://llm.test", "qwen3-14b", 60.0

    async def esegui(c, scelti, modelli, emit=None, progress=None):
        seen["stop_dopo"] = c.stop_dopo
        return []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def rollback(self):
            pass

    async def no_bus(sessionmaker):
        return None

    monkeypatch.setattr(dati, "DbFonte", FakeFonte)
    monkeypatch.setattr(cli.newsllm_settings, "model_config", model_config)
    monkeypatch.setattr(cli.banco_prove, "esegui", esegui)
    # the GPU's bus off (a fake session cannot be read: smmesh.load no longer hides a failed read, M1 17/12)
    monkeypatch.setattr(cli, "_bus", no_bus)
    async with httpx.AsyncClient() as http:
        code, _ = await cli.run_modelli_valuta(parse(*argv), lambda: Session(), http, now=FINO_A)
    assert code == 0 and seen["stop_dopo"] == atteso
