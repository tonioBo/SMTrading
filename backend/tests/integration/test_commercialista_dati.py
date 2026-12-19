"""Blocco B, sul database: che cosa legge il fascicolo (dati inventati) e i cambi salvati senza tabelle nuove."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal as D

import httpx
from commercialista_db import conto_alpaca, eseguito, registra, strumento

from smtrading.brokers.live.models import CashMovement
from smtrading.brokers.models import BrokerLink
from smtrading.commercialista import cambi, dati
from smtrading.commercialista.motore import calcola
from smtrading.ledger.models import JournalType
from smtrading.portfolios.models import Portfolio
from smtrading.storico.models import Bar1d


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
    assert r.quantita_broker == {"FINTA": D(3)} and [x[2] for x in r.anomalie] == [True]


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


async def test_only_real_money_accounts_and_only_their_real_operations(db_session):
    s = db_session
    p, link = await conto_alpaca(s)
    finto = Portfolio(name="finto", broker_link_id=None)
    carta = BrokerLink(name="prova paper", kind="alpaca_paper")
    s.add_all([finto, carta])
    await s.flush()
    su_carta = Portfolio(name="su carta", broker_link_id=carta.id)
    s.add(su_carta)
    await s.flush()
    ieri = datetime(2025, 3, 2, 15, tzinfo=UTC)
    await eseguito(s, su_carta.id, "FINTA", "buy", 1, 5, ieri)
    # prima del collegamento il portafoglio era simulato, poi su un conto di prova del broker
    f = await eseguito(s, p.id, "FINTA", "buy", 7, 5, ieri, source="sim")
    await registra(s, p.id, JournalType.FEE, -1, "commissione simulata", fill_id=f.id)
    await eseguito(s, p.id, "FINTA", "sell", 7, 5, ieri, link_id=carta.id)
    miei = [(a.id, b.id) for a, b in await dati.conti(s)]
    assert (p.id, link.id) in miei and not {finto.id, su_carta.id} & {a for a, _ in miei}
    assert await dati.primo_anno(s, p.id) == 2026 and await dati.primo_anno(s, su_carta.id) is None
    r = await dati.raccogli(s, p, link, [])
    assert [o.q for o in r.operazioni] == [D(2), D(1)] and r.simulate == 2
    assert all(c.operazione is None for c in r.commissioni) and len(r.commissioni) == 2 and not r.anomalie


async def test_an_account_no_longer_linked_keeps_its_dossier(db_session):
    s = db_session
    p, link = await conto_alpaca(s)
    p.broker_link_id = None
    await s.flush()
    assert (p.id, link.id) in [(a.id, b.id) for a, b in await dati.conti(s)]
    r = await dati.raccogli(s, p, link, [])
    assert len(r.operazioni) == 2 and r.versamenti and not r.anomalie


async def test_operations_on_another_real_account_take_the_numbers_away(db_session):
    s = db_session
    p, link = await conto_alpaca(s)
    altro = BrokerLink(name="eToro Altro real", kind="etoro_live", live_state="dry_run")
    s.add(altro)
    await s.flush()
    await eseguito(s, p.id, "FINTA", "buy", 1, 5, datetime(2026, 3, 6, 15, tzinfo=UTC), link_id=altro.id)
    r = await dati.raccogli(s, p, link, [])
    assert len(r.operazioni) == 2 and [x[2] for x in r.anomalie] == [True]


async def test_an_account_shared_by_two_portfolios_has_no_cash_of_its_own(db_session):
    s = db_session
    p, link = await conto_alpaca(s)
    s.add(Portfolio(name="secondo", broker_link_id=link.id))
    await s.flush()
    r = await dati.raccogli(s, p, link, [])
    assert (r.versamenti, r.movimenti, r.cassa_broker) == (None, None, None) and [x[2] for x in r.anomalie] == [False]


async def test_the_comparison_is_the_last_pass_not_the_last_row(db_session):
    """Un acquisto dopo l'ultimo confronto: le posizioni di adesso lo contano, il confronto no."""
    s = db_session
    p, link = await conto_alpaca(s)
    await eseguito(s, p.id, "FINTA", "buy", 4, 10, datetime(2026, 4, 1, 13, tzinfo=UTC))
    (await s.get(dati.Position, (p.id, "FINTA"))).qty = D(5)
    await s.flush()
    r = await dati.raccogli(s, p, link, [])
    assert r.quantita_broker == {"FINTA": D(1)} and r.confronto == "ok"
    link.last_account_snapshot = {**link.last_account_snapshot, "reconciled_at": "2026-04-01T14:00:00+00:00"}
    r = await dati.raccogli(s, p, link, [])
    assert r.quantita_broker == {"FINTA": D(5)} and r.quantita_il.astimezone(UTC).hour == 14


async def test_a_reconciliation_that_failed_or_waits_is_not_a_match(db_session):
    s = db_session
    p, link = await conto_alpaca(s)

    async def riga(ora, ok, diffs):
        s.add(dati.Reconciliation(broker_link_id=link.id, portfolio_id=p.id, ts=datetime(2026, 4, 2, ora, tzinfo=UTC), ok=ok, diffs=diffs))
        await s.flush()
        return await dati.raccogli(s, p, link, [])

    assert (await riga(1, False, [{"account": "cambiato"}])).confronto == "non riuscito"
    assert (await riga(2, True, [{"symbol": "FINTA", "skipped": "ordine in corso"}])).in_corso == ["FINTA"]
    assert (await riga(3, False, [{"cash": {"ours": "1", "broker": "0"}}])).confronto == "ok"  # la cassa ha il suo controllo
    link.last_account_snapshot = {"currency": "USD", "cash_available": "999.98"}
    assert (await dati.raccogli(s, p, link, [])).quantita_broker is None


async def test_deposits_dividends_reversed_fees_prices_and_currency(db_session):
    s = db_session
    p, link = await conto_alpaca(s)
    for n, (tipo, importo, valuta) in enumerate((("DIV", 5, "USD"), ("DIVNRA", -1, "USD"), ("FEE", -3, "USD"), ("CSD", 50, "EUR"))):
        s.add(CashMovement(link_id=link.id, broker_id=f"m{n}", kind=tipo, category="dividendo", day=date(2026, 3, 9), amount=D(importo),
                           currency=valuta, symbol="FINTA" if tipo.startswith("DIV") else None, status="ignorato"))
    j = await registra(s, p.id, JournalType.FEE, "-0.07", "commissione del broker REG 2026-03-04: doppia")
    await dati_storna(s, j)
    s.add(Bar1d(symbol="FINTA", day=date(2026, 4, 1), ts=datetime(2026, 4, 1, tzinfo=UTC), open=D(1), high=D(1), low=D(1), close=D(99),
                provider="prova"))
    link.last_account_snapshot = {**link.last_account_snapshot, "currency": "EUR"}
    await s.flush()
    r = await dati.raccogli(s, p, link, [date(2026, 3, 31)])
    assert r.versamenti == [(date(2026, 3, 1), D(1000))]
    assert [(m.tipo, m.importo) for m in r.movimenti] == [("DIV", D(5)), ("DIVNRA", D(-1))]
    assert sum(c.importo for c in r.commissioni) == D("0.02") and r.prezzi["FINTA"] == {date(2026, 3, 31): D(25)}
    assert r.cassa_broker is None


async def test_a_reversed_operation_is_dated_as_the_operation(db_session):
    s = db_session
    p, link = await conto_alpaca(s)
    f = await eseguito(s, p.id, "FINTA", "buy", 1, 10, datetime(2026, 3, 10, 15, tzinfo=UTC))
    await dati_storna(s, await s.get(dati.Journal, f.journal_id))
    assert [(x[0], x[2]) for x in (await dati.raccogli(s, p, link, [])).anomalie] == [(date(2026, 3, 10), True)]


async def dati_storna(s, journal):
    """Una registrazione che annulla `journal` (solo il legame: è ciò che legge il fascicolo)."""
    j = dati.Journal(
        type=JournalType.REVERSAL, author_type="admin", prev_hash="0" * 64, hash=uuid.uuid4().hex * 2, reversed_journal_id=journal.id)
    s.add(j)
    await s.flush()


async def test_after_a_holiday_the_ecb_is_asked_once_a_day(db_session):
    chieste = []

    def bce(r):
        chieste.append(1)
        return httpx.Response(200, text=f"KEY,TIME_PERIOD,OBS_VALUE\n{cambi.SERIE},2026-12-21,1.2\n{cambi.SERIE},2026-12-24,1.25\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(bce)) as http:
        for giorno in (28, 28, 29):  # venerdì 25 la BCE è chiusa
            c = await cambi.carica(db_session, date(2026, 12, 22), date(2026, 12, giorno), http)
            assert c.giorno(date(2026, 12, 25)) == D("1.25")
    assert len(chieste) == 2
