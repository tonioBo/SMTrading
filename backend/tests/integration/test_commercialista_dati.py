"""Blocco B, sul database: che cosa legge il fascicolo (dati inventati) e i cambi salvati senza tabelle nuove."""

from datetime import UTC, date, datetime
from decimal import Decimal as D

import httpx
from commercialista_db import conto_alpaca, eseguito, registra, strumento

from smtrading.commercialista import cambi, dati
from smtrading.commercialista.motore import calcola
from smtrading.ledger.models import JournalType


async def test_an_alpaca_account_matches_to_the_cent(db_session):
    s = db_session
    p, link = await conto_alpaca(s)
    assert (p.id, link.id) in [(a.id, b.id) for a, b in await dati.conti(s)]
    assert await dati.primo_anno(s, p.id) == 2026
    r = await dati.raccogli(s, p, link, [date(2026, 3, 31)])
    assert (r.broker, r.persona) == ("Alpaca", "Prova")
    assert [(o.giorno, o.lato) for o in r.operazioni] == [(date(2026, 3, 3), "buy"), (date(2026, 3, 4), "sell")]
    assert [(c.tipo, c.giorno, c.importo) for c in r.commissioni] == [
        ("REG", date(2026, 3, 4), D("0.01")), ("CAT", date(2026, 3, 4), D("0.01"))]
    assert r.versamenti == [(date(2026, 3, 1), D(1000))] and r.prezzi["FINTA"] == {date(2026, 3, 31): D(25)}
    bce = {date(2026, 3, g): D("1.25") for g in range(1, 32)}
    f = calcola(r, cambi.Cambi(bce), 2026, date(2026, 4, 1))
    assert (f.incasso, f.costo) == (D("16.00"), D("8.02"))
    assert {c.nome: c.esito for c in f.controlli} == {
        "Cassa": "ok", "Quantità": "ok", "Comprato e venduto": "ok", "Dividendi": "ok", "Titoli": "avviso"}


async def test_a_difference_of_the_broker_and_a_reversed_trade_are_told(db_session):
    s = db_session
    p, link = await conto_alpaca(s)
    s.add(dati.Reconciliation(broker_link_id=link.id, portfolio_id=p.id, ts=datetime(2026, 4, 2, tzinfo=UTC), ok=False,
                              diffs=[{"symbol": "FINTA", "ours": "1", "broker": "3"}]))
    await registra(s, p.id, JournalType.CORPORATE_ACTION, 1, "frazionamento")
    r = await dati.raccogli(s, p, link, [])
    assert r.quantita_broker == {"FINTA": D(3)} and len(r.anomalie) == 1


async def test_etoro_the_technical_correction_is_not_a_deposit(db_session):
    s = db_session
    p, link = await conto_alpaca(s, "eToro Prova")
    link.kind = "etoro_live"
    await strumento(s, "FINTA.DE", "Azienda Finta AG", "EUR")
    f = await eseguito(s, p.id, "FINTA.DE", "buy", 1, 10, datetime(2026, 3, 10, 15, tzinfo=UTC))
    await registra(s, p.id, JournalType.DEPOSIT, 7, dati.CORRECTION_PREFIX + "prova")
    await registra(s, p.id, JournalType.FEE, -1, "commissione manuale del broker: prova", fill_id=f.id)
    r = await dati.raccogli(s, p, link, [])
    assert (r.versamenti, r.movimenti, r.persona) == (None, None, "Prova")
    assert [x[1] for x in r.correzioni] == [D(7)]
    assert [c for c in r.commissioni if c.operazione] == [dati.Commissione("", None, D(1), str(f.id))]


async def test_the_rates_are_asked_once_and_kept(db_session):
    chieste = []

    def bce(r):
        chieste.append(str(r.url))
        righe = "".join(f"{cambi.SERIE},2026-03-{g:02},1.25\n" for g in range(2, 32))
        return httpx.Response(200, text="KEY,TIME_PERIOD,OBS_VALUE\n" + righe)

    async with httpx.AsyncClient(transport=httpx.MockTransport(bce)) as http:
        for _ in range(2):
            c = await cambi.carica(db_session, date(2026, 3, 3), date(2026, 4, 1), http)
            assert c.giorno(date(2026, 3, 31)) == D("1.25")
    assert len(chieste) == 1
