"""The «notizie» use scored against a gold set labelled blind by hand (`banco/oro.py`), not against the cards the
current model saved: a better model must not lose points for correcting the 4B."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from smtrading.banco import oro, prove, usi
from smtrading.banco.motori import Contesto
from smtrading.newsllm import prompt

FINO_A = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)


def voce(i, titolo, simbolo, tipo, direzione, importanza, grave, ambiguo=None):
    """The gold file's shape (r3-arricchito-1 fields; `ambiguo` names the doubtful field in the note)."""
    return {"news_id": i, "titolo": titolo, "sommario": None, "pubblicata": "2026-12-01T10:00:00Z",
            "fonte": "x", "provider": "alpaca", "etichette_fonte": [],
            "etichette": {"simbolo": simbolo, "titoli": [], "tipo": tipo, "direzione": direzione,
                          "grave_negativa": grave, "importanza": importanza},
            "ambiguo": ambiguo is not None, "nota": f"nota. [ambiguo: {ambiguo}: perché]" if ambiguo else "nota"}


VOCI = [
    voce(1, "HSBC Downgrades Intuit to Hold From Buy", "INTU", "giudizio_analisti", "negativa", 3, True),
    voce(2, "Brave Sues Google Over Alleged Antitrust Violations", "GOOGL|GOOG", "legale_regolatorio", "negativa", 2,
         False),
    voce(3, "Fed raises rates 25 basis points", None, "macro", "negativa", 3, False),
    voce(4, "Evercore ISI Adjusts Price Target on Motorola Solutions to $625 From $575", "MSI", "giudizio_analisti",
         "positiva", 2, False),
    voce(5, "Moody's revises Stellantis outlook to negative", "STLAM.MI", "giudizio_analisti", "negativa", 3, True),
    voce(6, "Is SES Priced Right Relative To Its Sales?", None, "altro", "neutra", 1, False, ambiguo="tipo"),
]


def lettura(v, **diff):
    e = {**v["etichette"], "grave": v["etichette"]["grave_negativa"], **diff}
    sym = e["simbolo"].split("|")[-1] if e["simbolo"] else None
    return SimpleNamespace(ok=True, seconds=1.5, simbolo_modello=sym, simbolo=sym, tipo=e["tipo"],
                           direzione=e["direzione"], importanza=e["importanza"], grave_modello=e["grave"],
                           grave_regola=False, tok_s=50.0, prompt_tok_s=900.0, errore=None, motivo="m")


def test_gold_file_shape_when_present():
    data = oro.carica()
    if data is None:
        pytest.skip("notizie_oro.json non ancora nel repository")
    voci = data["voci"]
    assert len(voci) >= 150
    for v in voci:
        e = oro.etichette(v)
        assert isinstance(v["news_id"], int) and v["titolo"]
        assert isinstance(v["etichette_fonte"], list)
        assert e["tipo"] in prompt.TIPI and e["direzione"] in prompt.DIREZIONI
        assert e["importanza"] in (1, 2, 3) and isinstance(e["grave_negativa"], bool)
        assert e["simbolo"] is None or isinstance(e["simbolo"], str)
        assert oro.ambigui(v) <= set(oro.TUTTI)
    assert len({v["news_id"] for v in voci}) == len(voci)
    assert sum(1 for v in voci if oro.etichette(v)["grave"] and "grave" not in oro.ambigui(v)) >= 10


def test_perfect_readings_score_100():
    r = oro.valuta([(v, lettura(v)) for v in VOCI], {})
    assert r["punteggio"] == 100.0
    m = r["metriche"]
    assert m["oro"]["voci"] == 6 and m["oro"]["ambigue"] == 1
    assert m["campi"]["simbolo"]["pct"] == 100.0 and m["grave"]["f1"] == 100.0 and m["grave"]["f2"] == 100.0
    assert m["disaccordi"] == []


def test_only_the_ambiguous_field_is_left_out():
    assert oro.ambigui(VOCI[5]) == {"tipo"}
    assert oro.ambigui({**VOCI[5], "nota": "dubbio"}) == set(oro.TUTTI)  # no field named: all out
    letture = [(v, lettura(v, tipo="macro") if v["news_id"] == 6 else lettura(v)) for v in VOCI]
    r = oro.valuta(letture, {})
    assert r["punteggio"] == 100.0
    assert next(c for c in r["casi"] if c.id == "6").punteggio == 100.0
    assert r["metriche"]["campi"]["tipo"]["su"] == 5 and r["metriche"]["campi"]["simbolo"]["su"] == 6
    assert r["metriche"]["disaccordi"][0]["campi"]["tipo"]["ambiguo"] is True


def test_missing_a_grave_costs_more_than_a_wrong_type():
    grave_perso = oro.valuta([(v, lettura(v, grave=False) if v["news_id"] == 1 else lettura(v)) for v in VOCI], {})
    tipo_sbagliato = oro.valuta([(v, lettura(v, tipo="altro") if v["news_id"] == 1 else lettura(v)) for v in VOCI], {})
    assert grave_perso["punteggio"] < tipo_sbagliato["punteggio"] < 100
    m = grave_perso["metriche"]
    assert m["grave"]["richiamo"] == 50.0 and m["grave"]["precisione"] == 100.0
    assert m["grave"]["mancati"] == 1 and m["grave"]["falsi_allarmi"] == 0
    falso_allarme = oro.valuta([(v, lettura(v, grave=True) if v["news_id"] == 2 else lettura(v)) for v in VOCI], {})
    assert falso_allarme["metriche"]["grave"]["falsi_allarmi"] == 1
    assert grave_perso["punteggio"] < falso_allarme["punteggio"]  # a miss is worse than a false alarm
    d = m["disaccordi"][0]
    assert d["news_id"] == 1 and d["campi"]["grave"] == {"oro": True, "modello": False, "ambiguo": False}
    lo, hi = grave_perso["intervallo"]
    assert lo <= grave_perso["punteggio"] <= hi


def test_symbol_alternatives_and_none():
    r = oro.valuta([(VOCI[1], lettura(VOCI[1], simbolo="GOOGL")), (VOCI[2], lettura(VOCI[2], simbolo="SPY"))], {})
    assert r["metriche"]["campi"]["simbolo"]["uguali"] == 1


def test_the_models_flag_is_scored_the_final_grave_reported_apart():
    """The code rule on top is the same for every model: the score is the model's own flag; the final grave the
    alerts act on (`rules.final_grave`) is reported too."""
    v = voce(9, "HSBC downgrades Intuit to Hold", "INTU", "giudizio_analisti", "negativa", 3, True)
    lett = lettura(v, grave=False)
    lett.grave_regola = True
    m = oro.valuta([(v, lett)], {})["metriche"]
    assert m["grave"]["richiamo"] == 0.0 and m["grave_finale"]["f1"] == 100.0


def test_importance_within_one_is_reported():
    r = oro.valuta([(VOCI[0], lettura(VOCI[0], importanza=2)), (VOCI[2], lettura(VOCI[2], importanza=1))], {})
    c = r["metriche"]["campi"]
    assert c["importanza"]["uguali"] == 0 and c["importanza_entro_1"]["uguali"] == 1


def test_an_invalid_answer_is_wrong_on_every_field():
    r = oro.valuta([(VOCI[0], None), (VOCI[1], lettura(VOCI[1]))], {})
    assert r["casi"][0].punteggio == 0.0 and r["casi"][0].json_ok is False
    assert r["metriche"]["campi"]["tipo"]["pct"] == 50.0


def test_agreement_with_the_saved_cards_is_secondary():
    salvate = {1: {"simbolo": "INTU", "tipo": "giudizio_analisti", "direzione": "negativa", "importanza": 3,
                   "grave": False},
               2: {"simbolo": "GOOGL", "tipo": "legale_regolatorio", "direzione": "negativa", "importanza": 2,
                   "grave": False}}
    r = oro.valuta([(v, lettura(v)) for v in VOCI], salvate)
    sec = r["metriche"]["secondario_accordo_salvate"]
    assert sec["su"] == 2 and sec["campi"]["grave"]["pct"] == 50.0
    base = r["metriche"]["salvate_contro_oro"]  # the current model's saved cards measured on the gold set
    assert base["su"] == 2 and base["campi"]["grave"]["pct"] == 50.0
    assert r["punteggio"] == 100.0  # the score does not depend on the saved cards


# -- the use, end to end with a fake database ------------------------------------------------------------------------


class FonteOro:
    def __init__(self, letture):
        self.letture = letture
        self.lette: list[int] = []

    async def notizie(self, fino_a, n):
        return []

    async def barre(self, simbolo, fino_a, giorni):
        return []

    async def notizie_classificate(self, http, modello, n, fino_a):
        raise AssertionError("con l'insieme d'oro non si usa più l'accordo come punteggio")

    async def leggi_notizia(self, src, v):
        self.lette.append(v["news_id"])
        return self.letture(v)

    async def schede_salvate(self, ids):
        return {}


def logs_server():
    def handler(req):
        return httpx.Response(200, text="load_tensors:        CUDA0 model buffer size =  2000.00 MiB\n")
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_notizie_use_scores_against_the_gold_file(tmp_path):
    path = tmp_path / "oro.json"
    path.write_text(json.dumps({"versione": "t", "voci": VOCI}), encoding="utf-8")
    fonte = FonteOro(lettura)
    async with logs_server() as http:
        ctx = Contesto(http=http, llm_url="http://llm.test", fonte=fonte, fino_a=FINO_A, oro=str(path))
        d = (await prove.prova(ctx, usi.uso("notizie"), "qwen3-14b")).as_dict()
    assert d["stato"] == "ok" and d["punteggio"] == 100.0
    assert fonte.lette == [1, 2, 3, 4, 5, 6]
    assert d["intervallo_95"] and d["json_validi_pct"] == 100.0
    assert d["metriche"]["oro"]["voci"] == 6
    assert d["secondi"]["mediana"] == 1.5


async def test_notizie_use_stops_when_the_model_is_down(tmp_path):
    from smtrading.newsllm.client import LlmUnavailable

    path = tmp_path / "oro.json"
    path.write_text(json.dumps({"versione": "t", "voci": VOCI}), encoding="utf-8")

    def giu(v):
        raise LlmUnavailable("connessione rifiutata")

    async with logs_server() as http:
        ctx = Contesto(http=http, llm_url="http://llm.test", fonte=FonteOro(giu), fino_a=FINO_A, oro=str(path))
        d = (await prove.prova(ctx, usi.uso("notizie"), "qwen3-14b")).as_dict()
    assert d["stato"] == "non raggiungibile"


async def test_without_a_gold_file_the_old_agreement_is_used(tmp_path):
    class Vecchia(FonteOro):
        async def notizie_classificate(self, http, modello, n, fino_a):
            return {"accordo": {k: {"pct": 80.0} for k in ("simbolo", "tipo", "direzione", "grave")},
                    "risposte": {"non_raggiungibile": False, "json_validi_pct": 100.0},
                    "secondi": {"primo": 3.0, "mediana": 1.0}, "token_al_secondo": {"generazione": 40.0},
                    "vram": None}

    async with logs_server() as http:
        ctx = Contesto(http=http, llm_url="http://llm.test", fonte=Vecchia(lettura), fino_a=FINO_A,
                       oro=str(tmp_path / "manca.json"))
        d = (await prove.prova(ctx, usi.uso("notizie"), "qwen3-14b")).as_dict()
    assert d["punteggio"] == 80.0
    assert "accordo" in d["metriche"]["nota"]


async def test_db_source_reads_the_gold_item_with_its_own_title_tags_and_summary(monkeypatch):
    from smtrading.banco import dati

    seen = {}

    async def read_one(session, src, news, *, testo=None, testo_dato=False):
        seen.update(id=news.id, title=news.title, symbols=news.symbols, testo=testo, testo_dato=testo_dato)
        return "lettura"

    monkeypatch.setattr(dati.newsllm_valuta, "read_one", read_one)
    v = {**VOCI[0], "etichette_fonte": ["INTU"], "sommario": "x" * 5000}
    assert await dati.DbFonte(session=None).leggi_notizia("src", v) == "lettura"
    assert seen["id"] == 1 and seen["symbols"] == ["INTU"] and seen["testo_dato"] is True
    assert seen["title"] == VOCI[0]["titolo"] and 200 <= len(seen["testo"]) < 5000  # cut as the job cuts it
