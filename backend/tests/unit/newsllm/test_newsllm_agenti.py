"""The compact `classificazione` the agents' news tools carry (smtrading.newsllm.agenti): the local model's reading
of a news item, «grave» as the sentinel decides it (`rules.final_grave`), no long fields."""

from datetime import UTC, datetime
from types import SimpleNamespace

from smtrading.newsllm import agenti

AT = datetime(2026, 12, 9, 21, 0, tzinfo=UTC)


def card(**kw):
    base = {"tipo": "giudizio_analisti", "direzione": "negativa", "grave_modello": False, "grave_regola": True,
            "motivo": "Downgrade a Underperform", "simbolo": "TSLA", "classified_at": AT, "simbolo_modello": "TSLA",
            "importanza": 3, "errore": None, "version": "v", "model": "m"}
    return SimpleNamespace(**{**base, **kw})


def test_compact_fields_only():
    out = agenti.classificazione(card(), "BNP Paribas cuts Tesla to Underperform")
    assert out == {"tipo": "giudizio_analisti", "grave": True, "direzione": "negativa",
                   "motivo": "Downgrade a Underperform", "simbolo_verificato": "TSLA",
                   "classificata_at": "2026-12-09T21:00:00+00:00"}


def test_grave_is_final_grave_not_the_models_flag():
    # the model's flag on an opinion piece does not count (the sentinel's rule)
    title = "Is Tesla Stock Could Be 22% Below Fair Value?"
    out = agenti.classificazione(card(grave_modello=True, grave_regola=False), title)
    assert out["grave"] is False
    out = agenti.classificazione(card(grave_modello=True, grave_regola=False), "Tesla recalls 2 million cars")
    assert out["grave"] is True


def test_empty_fields_left_out():
    out = agenti.classificazione(card(motivo=None, simbolo=None, direzione=None, tipo=None,
                                      grave_regola=False), "x")
    assert out == {"tipo": None, "grave": False, "simbolo_verificato": None,
                   "classificata_at": "2026-12-09T21:00:00+00:00"}


def test_grave_only_filter():
    items = [{"t": 1, "classificazione": {"grave": True}}, {"t": 2, "classificazione": {"grave": False}},
             {"t": 3}]
    assert [i["t"] for i in agenti.solo_gravi(items)] == [1]


def test_enriched_reading_riassunto_titoli_and_fact():
    titoli = [{"simbolo": "NVDA", "ruolo": "principale", "direzione": "positiva"},
              {"simbolo": "AMD", "ruolo": "concorrente", "direzione": "negativa"}]
    out = agenti.classificazione(card(riassunto="Commessa a Nvidia, persa da AMD.", titoli=titoli, simbolo="NVDA"),
                                 "Nvidia wins order", fatto=(42, 3))
    assert out["riassunto"] == "Commessa a Nvidia, persa da AMD."
    assert out["titoli"] == titoli
    assert (out["fatto_id"], out["n_fonti"]) == (42, 3)
    plain = agenti.classificazione(card(riassunto=None, titoli=[]), "x")
    assert not {"riassunto", "titoli", "fatto_id", "n_fonti"} & set(plain)


def test_one_item_per_fact_keeps_the_first_and_counts():
    items = [{"t": 1, "classificazione": {"fatto_id": 7, "n_fonti": 2}}, {"t": 2},
             {"t": 3, "classificazione": {"fatto_id": 7, "n_fonti": 2}}, {"t": 4, "classificazione": {"fatto_id": 8}}]
    assert [i["t"] for i in agenti.uno_per_fatto(items)] == [1, 2, 4]
