"""Ricerca notturna tables (migration 0084): nights, families, tries, candidates with RIC-n refs."""

from datetime import date

import pytest
from sqlalchemy.exc import IntegrityError

from smtrading.ricerca.models import (
    RicercaCandidata,
    RicercaFamiglia,
    RicercaNotte,
    RicercaProva,
    nuova_ref,
)


async def test_tables_and_ref_sequence(db_session):
    s = db_session
    s.add(RicercaNotte(notte=date(2026, 12, 12), stato="in_corso"))
    s.add(RicercaFamiglia(chiave="mp|rsi_reversion|AAPL", tipo="messa_a_punto", strategia="rsi_reversion",
                          ricetta={}, simboli=["AAPL"], valuta="USD"))
    await s.flush()
    s.add(RicercaProva(notte=date(2026, 12, 12), famiglia="mp|rsi_reversion|AAPL", passo="grossa",
                       params={"period": 14}, metriche={"sharpe": "1.2"}))
    refs = []
    for _ in range(2):
        ref = await nuova_ref(s)
        refs.append(ref)
        s.add(RicercaCandidata(ref=ref, famiglia="mp|rsi_reversion|AAPL", notte=date(2026, 12, 12),
                               nome="x", descrizione="y", strategia="rsi_reversion", params={},
                               simboli=["AAPL"], valuta="USD", metriche={}, controlli={}, dsr=0.97,
                               stato="in_attesa"))
    await s.flush()
    n1, n2 = (int(r.split("-")[1]) for r in refs)
    assert refs[0].startswith("RIC-") and n2 == n1 + 1


async def test_bad_state_refused(db_session):
    s = db_session
    s.add(RicercaFamiglia(chiave="k", tipo="nuova", strategia="combinata", ricetta={}, simboli=[], valuta="EUR"))
    await s.flush()
    s.add(RicercaCandidata(ref=await nuova_ref(s), famiglia="k", notte=date(2026, 12, 12), nome="x",
                           descrizione="y", strategia="combinata", params={}, simboli=[], valuta="EUR",
                           metriche={}, controlli={}, dsr=0.9, stato="boh"))
    with pytest.raises(IntegrityError):
        await s.flush()
