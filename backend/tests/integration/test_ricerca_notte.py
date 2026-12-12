"""The night in the `ricerca` container: planning, the resumable loop (a synchronous executor stands in for the
process pool), storing, the duplicate check, the window's end, pruning, the baskets and the fee conversion."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.activity.models import Decision
from smtrading.agents import service as agents
from smtrading.common.db import make_engine
from smtrading.fees.models import FeeRule, FeeScope, FeeSide
from smtrading.portfolios.models import PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.positions.models import Position
from smtrading.ricerca import dati as dati_mod
from smtrading.ricerca import notte, soglie, spazio, valuta
from smtrading.ricerca.models import RicercaCandidata, RicercaFamiglia, RicercaNotte, RicercaProva
from smtrading.seed import run_seed
from smtrading.storico.models import Bar1d

D = Decimal
NOTTE = date(2026, 12, 14)  # a Monday night
INSIDE = datetime(2026, 12, 14, 23, 0, tzinfo=soglie.ROMA).astimezone(UTC)
AFTER = datetime(2026, 12, 15, 6, 31, tzinfo=soglie.ROMA).astimezone(UTC)
CYCLE = (-2, -2, 1, 1, 1, 1)
RSI = {"period": 2, "buy_below": 20, "sell_above": 80}


class Sync:
    """The pool's interface, computed at submit."""

    def __init__(self):
        self.calls = 0

    def submit(self, fn, *args):
        self.calls += 1
        return fn(*args)

    def pronto(self, handle):
        return True

    def risultato(self, handle):
        return handle

    def termina(self):
        pass


async def _bars(s, symbol, n=1000, last=NOTTE):  # SMA 200 warms up in every window
    days, d = [], last
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    level = 100.0
    for i, day in enumerate(days):
        level += CYCLE[i % 6]
        c = D(f"{level:.2f}")
        s.add(Bar1d(symbol=symbol, day=day, ts=datetime(day.year, day.month, day.day, tzinfo=UTC),
                    open=c, high=c + 1, low=c - 1, close=c, volume=D(1000), provider="test"))


async def _approve(s, ceo, pid, ref="STR-R1", symbols=("AAPL", "MSFT"), params=None):
    s.add(Decision(agent_id=ceo.id, kind="strategy", summary=f"{ref} approvata",
                   details={"ref": ref, "status": "approvata", "strategy": "rsi_reversion",
                            "timeframe": "1d", "params": params or RSI},
                   symbols=list(symbols), portfolio_id=pid))


async def _setup(s):
    await run_seed(s)
    ceo, _ = await agents.create_agent(s, f"CEO {uuid.uuid4().hex[:6]}")
    p = await create_portfolio(s, name=f"Ricerca test {uuid.uuid4().hex[:6]}", initial_cash=D(10000))
    await s.flush()
    for sym in ("AAPL", "MSFT"):
        await _bars(s, sym)
    await _approve(s, ceo, p.id)
    await s.flush()
    return ceo, p


def _small(monkeypatch):
    monkeypatch.setattr(spazio, "FATTORI", (D(1), D("1.25")))
    monkeypatch.setattr(spazio, "PRIMARI", 2)
    monkeypatch.setattr(soglie, "MIN_BARRE", 300)


async def _night(fresh_db, monkeypatch, clock=lambda: INSIDE):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    return engine, sm, notte.Notte(sm, None, esecutore=Sync(), clock=clock)


async def test_full_night_small(fresh_db, monkeypatch):
    _small(monkeypatch)
    engine, sm, n = await _night(fresh_db, monkeypatch)
    async with sm() as s:
        await _setup(s)
        await s.commit()
    row = await n.esegui()
    assert row.stato == "completata" and row.famiglie == 1
    async with sm() as s:
        prove = await s.scalar(select(func.count()).select_from(RicercaProva))
        fam = await s.get(RicercaFamiglia, "mp|rsi_reversion|AAPL,MSFT")
        assert prove == row.combinazioni > 0
        assert fam.ultima_notte == NOTTE and fam.prove_totali == prove and fam.verdetto is not None
        assert fam.genitore_ref == "STR-R1"
    await engine.dispose()


async def test_resume_same_night_skips_done_families(fresh_db, monkeypatch):
    _small(monkeypatch)
    engine, sm, n = await _night(fresh_db, monkeypatch)
    async with sm() as s:
        await _setup(s)
        await s.commit()
    await n.esegui()
    async with sm() as s:
        before = await s.scalar(select(func.count()).select_from(RicercaProva))
        (await s.get(RicercaNotte, NOTTE)).stato = "in_corso"  # a restart inside the window
        await s.commit()
    row = await n.esegui()
    async with sm() as s:
        assert await s.scalar(select(func.count()).select_from(RicercaProva)) == before
    assert row.stato == "completata"
    await engine.dispose()


async def test_stops_at_window_end(fresh_db, monkeypatch):
    _small(monkeypatch)
    times = iter([INSIDE])
    engine, sm, n = await _night(fresh_db, monkeypatch, clock=lambda: next(times, AFTER))
    async with sm() as s:
        await _setup(s)
        await s.commit()
    row = await n.esegui()
    assert row.stato == "interrotta" and row.famiglie == 0
    async with sm() as s:
        assert await s.scalar(select(func.count()).select_from(RicercaProva)) == 0
    await engine.dispose()


async def test_non_funziona_skipped_for_30_days(db_session, monkeypatch):
    _small(monkeypatch)
    s: AsyncSession = db_session
    await _setup(s)
    key = "mp|rsi_reversion|AAPL,MSFT"
    s.add(RicercaFamiglia(chiave=key, tipo="messa_a_punto", strategia="rsi_reversion", ricetta={},
                          simboli=["AAPL", "MSFT"], valuta="", verdetto="non_funziona",
                          verdetto_at=INSIDE - timedelta(days=5), ultima_notte=NOTTE - timedelta(days=5)))
    await s.flush()
    assert key not in {f.chiave for f in await notte.pianifica(s, NOTTE)}
    fam = await s.get(RicercaFamiglia, key)
    fam.verdetto_at = INSIDE - timedelta(days=40)
    await s.flush()
    assert key in {f.chiave for f in await notte.pianifica(s, NOTTE)}
    fam.verdetto_at, fam.simboli = INSIDE - timedelta(days=5), ["AAPL"]  # its symbols changed
    await s.flush()
    assert key in {f.chiave for f in await notte.pianifica(s, NOTTE)}


def _esito(f, params):
    return valuta.Esito(chiave=f.chiave, prove=[{"passo": "grossa", "params": params,
                                                  "metriche": {"sharpe": D(2)}}],
                        n=1, somma=2.0, somma2=4.0, combinazioni=1,
                        candidato={"params": params, "oos": {"cagr_pct": D(9), "sharpe": D(2)},
                                   "sharpe": 2.0, "dsr": 0.99, "finestre_positive": "6/6",
                                   "per_simbolo": {}, "genitore_oos": None, "compra_tieni_oos": None,
                                   "media_operazione": D(12)},
                        controlli={"plateau": True, "dsr": True})


async def test_salva_creates_candidate_and_refuses_duplicates(db_session, monkeypatch):
    _small(monkeypatch)
    s = db_session
    await _setup(s)
    [f] = await notte.pianifica(s, NOTTE)
    dati, _ = await dati_mod.carica(s, list(f.simboli), f.portafoglio_id, NOTTE)
    other = {**f.base, "buy_below": D(15)}
    stranger = notte.Attiva("STR-X", "rsi_reversion", {"period": 30, "buy_below": D(10), "sell_above": D(90)},
                            {sym: [0] * 400 + [1] * 104 for sym in f.simboli})
    c = await notte.salva(s, NOTTE, f, _esito(f, other), dati.barre, [stranger])
    assert c is not None and c.ref.startswith("RIC-") and c.stato == "in_attesa"
    assert c.nome.startswith("RSI") or "·" in c.nome
    fam = await s.get(RicercaFamiglia, f.chiave)
    assert fam.verdetto == "candidata" and fam.prove_totali == 1
    # the same rules as an active strategy: a duplicate, no candidate
    pos = {sym: valuta.posizioni("rsi_reversion", other, dati.barre[sym]) for sym in f.simboli}
    twin = notte.Attiva("STR-X2", "rsi_reversion", other, pos)
    assert await notte.salva(s, NOTTE, f, _esito(f, other), dati.barre, [twin]) is None
    fam = await s.get(RicercaFamiglia, f.chiave)
    assert "doppione" in fam.motivo and fam.verdetto == "non_funziona"
    assert await s.scalar(select(func.count()).select_from(RicercaCandidata)
                          .where(RicercaCandidata.famiglia == f.chiave)) == 1


async def test_prune_keeps_recent(db_session):
    s = db_session
    s.add(RicercaFamiglia(chiave="k|prune", tipo="nuova", strategia="combinata", ricetta={}, simboli=[],
                          valuta="EUR"))
    await s.flush()
    for d in (NOTTE - timedelta(days=100), NOTTE - timedelta(days=10)):
        s.add(RicercaProva(notte=d, famiglia="k|prune", passo="grossa", params={}, metriche={}))
    await s.flush()
    await notte.pota(s, NOTTE)
    left = list(await s.scalars(select(RicercaProva.notte).where(RicercaProva.famiglia == "k|prune")))
    assert left == [NOTTE - timedelta(days=10)]


async def test_panieri_and_fee_conversion(db_session, monkeypatch):
    monkeypatch.setattr(soglie, "MIN_BARRE", 300)
    s = db_session
    ceo, p = await _setup(s)
    await _bars(s, "BTC-USD")
    await _bars(s, "EURUSD", n=5)
    await _bars(s, "SPY")
    await _approve(s, ceo, p.id, ref="STR-R2", symbols=("BTC-USD", "NVDA", "SPY"))
    s.add(FeeRule(name=f"{p.name} fisso", scope=FeeScope.portfolio, scope_ref=str(p.id), side=FeeSide.both,
                  currency="EUR", fixed=D(1), pct=D(0)))
    await s.flush()
    [b] = [x for x in await dati_mod.panieri(s) if x.portafoglio_id == str(p.id)]
    assert b.simboli == ("AAPL", "MSFT", "SPY")  # crypto left out (none held), NVDA without stored bars
    assert b.valuta == p.base_currency
    d, _warnings = await dati_mod.carica(s, ["AAPL"], str(p.id), NOTTE)
    rule = d.commissioni["AAPL"]
    assert rule.currency == "USD" and rule.fixed == _last_close()  # 1 EUR at the stored EURUSD close
    assert len(d.barre["AAPL"]) == 1000


def _last_close() -> Decimal:
    level = 100.0
    for i in range(5):
        level += CYCLE[i % 6]
    return D(f"{level:.2f}")


async def test_parent_is_not_a_duplicate_of_its_own_tuning(db_session, monkeypatch):
    """A messa a punto holds nearly the parent's days: the parent (its genitore_ref) is left out of the duplicate check."""
    _small(monkeypatch)
    s = db_session
    await _setup(s)
    [f] = await notte.pianifica(s, NOTTE)
    dati, _ = await dati_mod.carica(s, list(f.simboli), f.portafoglio_id, NOTTE)
    other = {**f.base, "buy_below": D(15)}
    pos = {sym: valuta.posizioni("rsi_reversion", other, dati.barre[sym]) for sym in f.simboli}
    parent = notte.Attiva(f.genitore_ref, "rsi_reversion", other, pos)
    c = await notte.salva(s, NOTTE, f, _esito(f, other), dati.barre, [parent])
    assert c is not None


async def test_family_with_live_candidate_is_not_replanned_nor_its_own_duplicate(db_session, monkeypatch):
    _small(monkeypatch)
    s = db_session
    await _setup(s)
    [f] = await notte.pianifica(s, NOTTE)
    dati, _ = await dati_mod.carica(s, list(f.simboli), f.portafoglio_id, NOTTE)
    other = {**f.base, "buy_below": D(15)}
    c = await notte.salva(s, NOTTE - timedelta(days=1), f, _esito(f, other), dati.barre, [])
    assert c is not None
    assert f.chiave not in {x.chiave for x in await notte.pianifica(s, NOTTE)}  # in test: not redone
    pos = {sym: valuta.posizioni("rsi_reversion", other, dati.barre[sym]) for sym in f.simboli}
    mine = notte.Attiva(c.ref, "rsi_reversion", other, pos, famiglia=f.chiave)
    again = await notte.salva(s, NOTTE, f, _esito(f, other), dati.barre, [mine])
    assert again is not None  # its own earlier candidate is no duplicate
    fam = await s.get(RicercaFamiglia, f.chiave)
    assert fam.verdetto == "candidata"


async def test_a_family_failing_to_store_does_not_stop_the_night(fresh_db, monkeypatch):
    _small(monkeypatch)
    engine, sm, n = await _night(fresh_db, monkeypatch)
    async with sm() as s:
        await _setup(s)
        await s.commit()

    async def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(notte, "salva", boom)
    row = await n.esegui()
    assert row.stato == "completata" and row.famiglie == 1
    async with sm() as s:
        fam = await s.get(RicercaFamiglia, "mp|rsi_reversion|AAPL,MSFT")
        assert fam.verdetto == "insufficiente" and "errore" in fam.motivo and fam.ultima_notte == NOTTE
    await engine.dispose()


async def _hold(s, pid, *symbols):
    for sym in symbols:
        s.add(Position(portfolio_id=pid, symbol=sym, qty=D(1), avg_price=D(100)))
    await s.flush()


async def test_panieri_follow_the_portfolios_not_the_campaigns(db_session, monkeypatch):
    """No campaign at all: every live portfolio gives its basket, but the Laboratorio, the twins, the hidden test
    portfolios and the archived ones."""
    monkeypatch.setattr(soglie, "MIN_BARRE", 300)
    s = db_session
    _, p = await _setup(s)  # approved on AAPL and MSFT
    await _bars(s, "SPY")
    await _hold(s, p.id, "SPY")
    others = {}
    for kind in ("lab", "gemello", "nascosto", "archiviato"):
        q = await create_portfolio(s, name=f"{kind} {uuid.uuid4().hex[:6]}", initial_cash=D(4000))
        await _hold(s, q.id, "AAPL", "MSFT", "SPY")
        others[kind] = q
    others["lab"].lab = True
    others["gemello"].twin_of_id = p.id
    others["nascosto"].in_totals = False
    others["archiviato"].status = PortfolioStatus.archived
    p.status = PortfolioStatus.reduce_only  # a risk halt does not stop the research
    await s.flush()
    found = {b.portafoglio_id: b for b in await dati_mod.panieri(s, NOTTE)}
    assert found[str(p.id)].simboli == ("AAPL", "MSFT", "SPY")  # held and approved together
    assert not {str(q.id) for q in others.values()} & set(found)
    keys = {f.portafoglio_id for f in await notte.pianifica(s, NOTTE) if f.tipo == "nuova"}
    assert str(p.id) in keys


async def test_panieri_skip_a_basket_that_can_never_pass(db_session, monkeypatch):
    monkeypatch.setattr(soglie, "MIN_BARRE", 300)
    s = db_session
    _, p = await _setup(s)  # two symbols: one always makes 50% or more of the result
    reasons: list[str] = []
    assert str(p.id) not in {b.portafoglio_id for b in await dati_mod.panieri(s, NOTTE, reasons)}
    [r] = [x for x in reasons if p.name in x]
    assert "2 simboli" in r and "3" in r and "40%" in r


async def test_panieri_cap_keeps_the_held_symbols(db_session, monkeypatch):
    monkeypatch.setattr(soglie, "MIN_BARRE", 300)
    monkeypatch.setattr(soglie, "MAX_SIMBOLI_PANIERE", 3)
    s = db_session
    ceo, p = await _setup(s)
    await _bars(s, "SPY", n=1000)
    await _bars(s, "NVDA", n=400)  # the shortest history, but held
    await _approve(s, ceo, p.id, ref="STR-R2", symbols=("SPY",))
    await _hold(s, p.id, "NVDA")
    [b] = [x for x in await dati_mod.panieri(s, NOTTE) if x.portafoglio_id == str(p.id)]
    assert len(b.simboli) == 3 and "NVDA" in b.simboli


async def test_night_without_new_families_leaves_a_warning_once(fresh_db, monkeypatch):
    _small(monkeypatch)
    engine, sm, n = await _night(fresh_db, monkeypatch)
    async with sm() as s:
        _, p = await _setup(s)  # two symbols only: no basket
        await s.commit()
    row = await n.esegui()
    [a] = row.avvisi
    assert "nessuna strategia nuova" in a and p.name in a
    async with sm() as s:
        (await s.get(RicercaNotte, NOTTE)).stato = "in_corso"  # a restart does not repeat it
        await s.commit()
    assert (await n.esegui()).avvisi == [a]
    await engine.dispose()


async def test_new_families_warning_says_already_tried_and_not_after_a_restart(db_session, monkeypatch):
    monkeypatch.setattr(soglie, "MIN_BARRE", 300)
    s = db_session
    _, p = await _setup(s)
    await _bars(s, "SPY")
    await _hold(s, p.id, "SPY")
    avvisi: list[str] = []
    new = [f for f in await notte.pianifica(s, NOTTE, avvisi) if f.tipo == "nuova"]
    assert new and avvisi == []
    for f in new:
        s.add(RicercaFamiglia(chiave=f.chiave, tipo="nuova", strategia=f.strategia, ricetta={},
                              simboli=list(f.simboli), valuta="EUR", verdetto="non_funziona",
                              verdetto_at=INSIDE - timedelta(days=5), ultima_notte=NOTTE - timedelta(days=5)))
    await s.flush()
    await notte.pianifica(s, NOTTE, avvisi)
    assert len(avvisi) == 1 and "30 giorni" in avvisi[0]
    (await s.get(RicercaFamiglia, new[0].chiave)).ultima_notte = NOTTE  # done tonight, before a restart
    await s.flush()
    again: list[str] = []
    await notte.pianifica(s, NOTTE, again)
    assert again == []
