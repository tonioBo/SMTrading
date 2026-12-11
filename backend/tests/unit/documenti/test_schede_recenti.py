"""Uso 7 «prima dei conti» reads uso 6's document cards through a hook resolved at call time
(`primadeiconti.documenti.AGGANCIO`): after both merges it must resolve to `documenti.schede.schede_recenti`, with
the contract uso 7 expects ({titolo, data "YYYY-MM-DD", tipo, sintesi, link})."""

import importlib
import inspect
from datetime import date, timedelta

from smtrading.documenti import schede
from smtrading.primadeiconti import documenti as pdc_documenti

CARD = {"simbolo": "AAPL", "fonte": "sec", "tipo": "10-Q", "voci": [], "titolo": "Apple 10-Q", "data": "2026-12-05",
        "link": "https://www.sec.gov/x", "impatto": "medio", "motivo": "Margini in calo",
        "fatti_chiave": [{"testo": "Ricavi 94,9 mld", "numeri": ["94,9"]}, {"testo": "Utile per azione 1,64."},
                         {"testo": "Terzo fatto non incluso"}],
        "segnali_allarme": [], "fatti_scartati": 0, "modello": "m", "letto_at": None}


def test_uso7_hook_resolves_to_uso6_adapter():
    mod_name, _, fn_name = pdc_documenti.AGGANCIO.partition(":")
    fn = getattr(importlib.import_module(mod_name), fn_name)
    assert fn is schede.schede_recenti and inspect.iscoroutinefunction(fn)
    params = inspect.signature(fn).parameters
    assert list(params)[:2] == ["session", "symbol"] and params["giorni"].kind is inspect.Parameter.KEYWORD_ONLY


def test_scheda_breve_maps_the_keys_uso7_expects():
    out = schede.scheda_breve(CARD)
    assert set(out) == set(pdc_documenti.CAMPI)
    assert out == {"titolo": "Apple 10-Q", "data": "2026-12-05", "tipo": "10-Q", "link": "https://www.sec.gov/x",
                   "sintesi": "Margini in calo. Ricavi 94,9 mld. Utile per azione 1,64."}
    assert schede.scheda_breve({**CARD, "motivo": None, "fatti_chiave": []})["sintesi"] is None
    assert len(schede.scheda_breve({**CARD, "motivo": "x" * 1000})["sintesi"]) == schede.SINTESI_MAX


async def test_documenti_recenti_reads_through_the_hook(monkeypatch):
    seen = {}

    async def fake_read_cards(session, symbol, since=None, limit=20):
        seen.update(symbol=symbol, since=since)
        return [CARD]

    monkeypatch.setattr(schede, "read_cards", fake_read_cards)
    out = await pdc_documenti.documenti_recenti(object(), "AAPL", giorni=30)
    assert seen["symbol"] == "AAPL" and isinstance(seen["since"], date)
    assert abs((date.today() - timedelta(days=30) - seen["since"]).days) <= 1
    assert out == [schede.scheda_breve(CARD)]
