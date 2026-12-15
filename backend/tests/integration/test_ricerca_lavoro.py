"""The worker side of the Ricerca notturna: admissions to the hidden test portfolios (caps, waiting list), the
evaluation through the twins' engine, the judgement after 20 days (proposal to the CEO, retirements), the
real-account gate of the RIC refs and the morning report."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from general_view import link_real_money
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_twins import FALLING, RSI, SYM, _bars

from smtrading.agents.models import Agent
from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.consensi import service as consensi
from smtrading.engine.execution import execute_fill
from smtrading.engine.models import Order, OrderSide, OrderType
from smtrading.engine.quotesource import FakeMarketData
from smtrading.engine.service import PlaceOrderRequest, _check_lab, place_order
from smtrading.events import discard_post_commit
from smtrading.fees.models import FeeRule, FeeScope, FeeSide
from smtrading.instruments.market_hours import set_closures
from smtrading.portfolios.models import Portfolio, PortfolioStatus, hidden_portfolio_ids
from smtrading.portfolios.service import create_portfolio
from smtrading.ricerca import giudizio, prove_vive, regole, soglie
from smtrading.ricerca.lavoro import RicercaJob
from smtrading.ricerca.models import RicercaCandidata, RicercaFamiglia, RicercaNotte, nuova_ref
from smtrading.risk.models import Notification
from smtrading.seed import run_seed
from smtrading.telegram.models import TelegramOutbox

D = Decimal
WED = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
SUN = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
MON = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
OPEN = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # Tuesday, NASDAQ open
AFTER_CLOSE = datetime(2026, 11, 25, 21, 40, tzinfo=UTC)  # the twins' test day


@pytest.fixture(autouse=True)
def _no_closures():
    set_closures([])
    yield
    set_closures([])


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    from smtrading.common.config import get_settings
    for k, v in (("SMT_DATABASE_URL", "postgresql+asyncpg://unused/x"),
                 ("SMT_REDIS_URL", "redis://unused:6379/0"), ("SMT_MASTER_KEY", "k"),
                 ("SMT_ADMIN_EMAIL", "a@example.com"), ("SMT_ADMIN_PASSWORD", "p"),
                 ("SMT_TZ", "Europe/Rome")):
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


def _qs() -> FakeMarketData:
    qs = FakeMarketData()
    qs.set_fx("EUR", "USD", D("1.25"))
    qs.set_quote(SYM, D("99.9"), D("100"), D("100"))
    return qs


async def _world(s):
    await run_seed(s)
    ceo = Agent(name="CEO", token_prefix=uuid.uuid4().hex[:8], token_hash="x")
    s.add(ceo)
    origin = await create_portfolio(s, name=f"Origine {uuid.uuid4().hex[:6]}", initial_cash=D(10000),
                                    slippage_bps=7)
    s.add(FeeRule(name=f"{origin.name} – fisso", scope=FeeScope.portfolio, scope_ref=str(origin.id),
                  side=FeeSide.both, currency="EUR", fixed=D(1), pct=D(0)))
    fam = RicercaFamiglia(chiave=f"mp|rsi_reversion|{SYM}|{uuid.uuid4().hex[:4]}", tipo="messa_a_punto",
                          strategia="rsi_reversion", ricetta={}, simboli=[SYM], valuta="USD",
                          genitore_ref="STR-9", verdetto="candidata")
    s.add(fam)
    await s.flush()
    return ceo, origin, fam


async def _cand(s, fam, origin, *, dsr=0.96, stato="in_attesa", dal=WED, params=None, **kw):
    c = RicercaCandidata(ref=await nuova_ref(s), famiglia=fam.chiave, notte=dal.date(), nome=f"RSI {dsr}",
                         descrizione="Messa a punto di STR-9", strategia="rsi_reversion",
                         params=params or RSI, simboli=[SYM], valuta="USD", genitore_ref="STR-9",
                         origine_id=origin.id, metriche={"media_operazione": "2", "oos": {"cagr_pct": "9.4"}},
                         controlli={}, dsr=dsr, stato=stato, in_attesa_dal=dal, **kw)
    s.add(c)
    await s.flush()
    return c


async def test_admission_caps(db_session):
    s = db_session
    _, origin, fam = await _world(s)
    cands = [await _cand(s, fam, origin, dsr=0.90 + i / 100) for i in range(8)]
    admitted = await prove_vive.ammetti(s, WED)
    assert sorted(c.ref for c in admitted) == sorted(c.ref for c in cands[-3:])
    assert all(c.stato == "in_prova" and c.portafoglio_id is not None for c in admitted)
    assert await prove_vive.ammetti(s, WED + timedelta(hours=1)) == []


async def test_full_test_slots_admit_none(db_session):
    s = db_session
    _, origin, fam = await _world(s)
    for _ in range(soglie.MAX_IN_PROVA):
        await _cand(s, fam, origin, stato="in_prova", in_prova_dal=WED - timedelta(days=40))
    await _cand(s, fam, origin, dsr=0.99)
    assert await prove_vive.ammetti(s, WED) == []


async def test_weekly_cap_resets_on_monday(db_session):
    s = db_session
    _, origin, fam = await _world(s)
    for i in range(8):
        await _cand(s, fam, origin, dsr=0.90 + i / 100)
    assert len(await prove_vive.ammetti(s, WED)) == 3
    assert await prove_vive.ammetti(s, SUN) == []
    assert len(await prove_vive.ammetti(s, MON)) == 3  # a new week; 6 in prova now
    assert await prove_vive.ammetti(s, MON + timedelta(days=7)) == []  # full


async def test_waiting_list_expires_after_30_days(db_session):
    s = db_session
    _, origin, fam = await _world(s)
    old = await _cand(s, fam, origin, dsr=0.99, dal=WED - timedelta(days=31))
    young = await _cand(s, fam, origin, dsr=0.90, dal=WED - timedelta(days=29))
    admitted = await prove_vive.ammetti(s, WED)
    assert old.stato == "scaduta" and old.chiusa_at == WED
    assert [c.ref for c in admitted] == [young.ref]


async def test_hidden_portfolio_shape(db_session):
    s = db_session
    _, origin, fam = await _world(s)
    c = await _cand(s, fam, origin)
    [c] = await prove_vive.ammetti(s, WED)
    p = await s.get(Portfolio, c.portafoglio_id)
    assert p.name.startswith("Ricerca · ") and p.base_currency == "EUR"
    assert p.slippage_bps == 7 and p.risk_profile_id == origin.risk_profile_id
    assert not p.in_totals and not p.neurograph_export and p.twin_of_id is None
    assert p.id in set(await s.scalars(hidden_portfolio_ids()))
    from smtrading.valuation.service import value_portfolio
    assert (await value_portfolio(s, _qs(), p.id)).equity_raw == D(4000)
    rules = list(await s.scalars(select(FeeRule).where(FeeRule.scope_ref == str(p.id))))
    assert len(rules) == 1 and rules[0].fixed == D(1)
    from smtrading.agents.models import AgentPortfolio
    assert await s.scalar(select(func.count()).select_from(AgentPortfolio)
                          .where(AgentPortfolio.portfolio_id == p.id)) == 0
    plan = prove_vive.piano(c)
    assert plan.ref == c.ref and plan.symbols == (SYM,) and plan.type == "rsi_reversion"


async def _round_trips(s, qs, pid, n, buy="100", sell="110"):
    for i in range(n):
        for side, bid, ask in (("buy", D(buy) - D("0.1"), D(buy)), ("sell", D(sell), D(sell) + D("0.1"))):
            qs.set_quote(SYM, bid, ask, None)
            o = await place_order(s, qs, PlaceOrderRequest(
                portfolio_id=pid, symbol=SYM, side=OrderSide(side), type=OrderType.market, qty=D(1),
                client_order_id=f"t{i}{side}{uuid.uuid4().hex[:4]}"), now=OPEN)
            await execute_fill(s, qs, o.id, quote=(await qs.get_quotes([SYM]))[SYM])
    discard_post_commit(s)


async def _in_prova(s, days_ago, **kw):
    ceo, origin, fam = await _world(s)
    now = datetime.now(UTC)
    c = await _cand(s, fam, origin, dal=now - timedelta(days=days_ago + 1))
    [c] = await prove_vive.ammetti(s, now - timedelta(days=days_ago))
    for k, v in kw.items():
        setattr(c, k, v)
    await s.flush()
    return ceo, fam, c


async def test_proposal_after_20_days_notifies_ceo(db_session):
    s, qs = db_session, _qs()
    ceo, _, c = await _in_prova(s, 35)
    await _round_trips(s, qs, c.portafoglio_id, 10)
    now = datetime.now(UTC)
    await giudizio.giudica(s, qs, now.astimezone(soglie.ROMA).date(), now)
    assert c.stato == "proposta" and c.proposta_at == now and c.criteri["all_met"] is True
    [n] = list(await s.scalars(select(Notification).where(Notification.kind == "ricerca.proposta",
                                                          Notification.payload["ref"].astext == c.ref)))
    assert n.agent_id == str(ceo.id)
    assert "STR-9" in n.payload["testo"] and "stessi due periodi" in n.payload["testo"]
    assert "modificata" not in n.payload["testo"]
    assert n.payload["nome"] == c.nome


async def test_stale_with_few_trades_not_dead(db_session):
    s, qs = db_session, _qs()
    _, fam, c = await _in_prova(s, 90)
    await _round_trips(s, qs, c.portafoglio_id, 3)
    now = datetime.now(UTC)
    await giudizio.giudica(s, qs, now.astimezone(soglie.ROMA).date(), now)
    assert c.stato == "ritirata" and c.motivo == "non provata abbastanza"
    assert fam.verdetto == "candidata"


async def test_losing_after_20_days_is_dead(db_session):
    s, qs = db_session, _qs()
    _, fam, c = await _in_prova(s, 32)  # 20+ trading days
    await _round_trips(s, qs, c.portafoglio_id, 4, buy="200", sell="50")  # -600 USD: over 10% of 4.000 EUR
    now = datetime.now(UTC)
    await giudizio.giudica(s, qs, now.astimezone(soglie.ROMA).date(), now)
    assert c.stato == "ritirata" and c.motivo.startswith("non funziona")
    assert fam.verdetto == "non_funziona"


async def test_archived_hidden_portfolio_retires_candidate(db_session):
    s, qs = db_session, _qs()
    _, _, c = await _in_prova(s, 5)
    (await s.get(Portfolio, c.portafoglio_id)).status = PortfolioStatus.archived
    await s.flush()
    now = datetime.now(UTC)
    await giudizio.giudica(s, qs, now.astimezone(soglie.ROMA).date(), now)
    assert c.stato == "ritirata" and c.motivo == "portafoglio archiviato"


async def test_approval_then_second_period_asks_the_owner(db_session):
    s, qs = db_session, _qs()
    ceo, _, c = await _in_prova(s, 60)
    await _round_trips(s, qs, c.portafoglio_id, 10)
    now = datetime.now(UTC)
    today = now.astimezone(soglie.ROMA).date()
    await giudizio.giudica(s, qs, today, now)
    assert c.stato == "proposta"
    from smtrading.activity.models import Decision
    s.add(Decision(agent_id=ceo.id, kind="strategy", summary=f"{c.ref} approvata",
                   details={"ref": c.ref, "status": "approvata"}))
    await s.flush()
    await giudizio.giudica(s, qs, today, now)
    assert c.approvata_at == now and c.reale_dal is None
    c.approvata_at = now - timedelta(days=35)
    await s.flush()
    await giudizio.giudica(s, qs, today, now)
    assert c.reale_dal is None  # owner 12/12 23:20: only his yes in the portal (test_consensi_reali)
    assert (await consensi.stato(s, c.ref)).si_possibile


async def test_ric_entry_refused_on_real_before_second_period(db_session):
    s = db_session
    ceo, origin, fam = await _world(s)
    c = await _cand(s, fam, origin, stato="proposta")
    await _status(s, ceo, c.ref, "approvata")
    real = await create_portfolio(s, name=f"Reale {uuid.uuid4().hex[:6]}", initial_cash=D(1000))
    await link_real_money(s, real.id)
    with pytest.raises(SMTError) as e:
        await regole.check_ricerca_entry(s, real, c.ref)
    assert e.value.code == ErrorCode.FORBIDDEN and "secondo periodo" in e.value.message
    req = PlaceOrderRequest(portfolio_id=real.id, symbol=SYM, side=OrderSide.buy, type=OrderType.market,
                            qty=D(1), client_order_id=c.ref, source="agent")
    with pytest.raises(SMTError):
        await _check_lab(s, req, real)  # the engine's hook
    sell = PlaceOrderRequest(portfolio_id=real.id, symbol=SYM, side=OrderSide.sell, type=OrderType.market,
                             qty=D(1), client_order_id=c.ref, source="agent")
    await _check_lab(s, sell, real)  # exits are never checked
    sim = await create_portfolio(s, name=f"Sim {uuid.uuid4().hex[:6]}", initial_cash=D(1000))
    await regole.check_ricerca_entry(s, sim, c.ref)  # simulated: allowed
    await _ammetti_reale(s, c)
    await regole.check_ricerca_entry(s, real, c.ref)
    await regole.check_ricerca_entry(s, real, "STR-1")  # not a RIC ref: not this rule's business


async def _ammetti_reale(s, c):
    """The second period done and the owner's yes."""
    now = datetime.now(UTC)
    c.approvata_at, c.criteri = now, {"reale_ready": True}
    await s.flush()
    await consensi.chiedi(s, c.ref, now, now, "serve il tuo sì")
    await consensi.si(s, c.ref, "matteo@example.com", D(500), now)


@pytest.fixture
async def sm(fresh_db):
    engine = make_engine(fresh_db)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_evaluation_places_next_open_order(sm):
    qs = _qs()
    qs.set_quote(SYM, D("174.9"), D("175.1"), D(175))
    qs.set_bars(SYM, _bars(FALLING, date(2026, 11, 25)))
    async with sm() as s:
        _, origin, fam = await _world(s)
        c = await _cand(s, fam, origin, dal=AFTER_CLOSE - timedelta(days=1))
        await s.commit()
        ref = c.ref
    job = RicercaJob(sm, qs, None, clock=lambda: AFTER_CLOSE)
    await job.tick()
    async with sm() as s:
        c = await s.scalar(select(RicercaCandidata).where(RicercaCandidata.ref == ref))
        assert c.stato == "in_prova"
        [o] = list(await s.scalars(select(Order).where(Order.portfolio_id == c.portafoglio_id)))
        assert o.side == OrderSide.buy and o.source == "gemello" and o.client_order_id.endswith(ref)
    await job.tick()  # the same day again: nothing twice
    async with sm() as s:
        assert await s.scalar(select(func.count()).select_from(Order)
                              .where(Order.portfolio_id == c.portafoglio_id)) == 1


async def test_morning_report_once(sm):
    night = date(2026, 12, 14)
    morning = datetime(2026, 12, 15, 7, 45, tzinfo=soglie.ROMA).astimezone(UTC)
    async with sm() as s:
        _, origin, fam = await _world(s)
        s.add(RicercaNotte(notte=night, stato="completata", famiglie=200, combinazioni=9000, candidate=12,
                           scartate=150, secondi=28000, avvisi=[("controlli forse troppo larghi: 12 candidate "
                                                                 "in una notte")]))
        for i in range(5):
            await _cand(s, fam, origin, dsr=0.95 + i / 100, dal=morning - timedelta(hours=8))
        await s.execute(RicercaCandidata.__table__.update().values(notte=night))
        await s.commit()
    early = RicercaJob(sm, _qs(), None, clock=lambda: morning - timedelta(minutes=30))
    await early.tick()
    async with sm() as s:
        assert await s.scalar(select(func.count()).select_from(TelegramOutbox)
                              .where(TelegramOutbox.category == "ricerca")) == 0
    job = RicercaJob(sm, _qs(), None, clock=lambda: morning)
    await job.tick()
    await job.tick()
    async with sm() as s:
        [row] = list(await s.scalars(select(TelegramOutbox).where(TelegramOutbox.category == "ricerca")))
    lines = [ln for ln in row.text.splitlines() if ln[:2] in ("1.", "2.", "3.", "4.")]
    assert len(lines) == 3 and "Attenzione: controlli forse troppo larghi" in row.text


async def test_proposals_do_not_hold_test_slots(db_session):
    s = db_session
    _, origin, fam = await _world(s)
    for _ in range(soglie.MAX_IN_PROVA):
        await _cand(s, fam, origin, stato="proposta", in_prova_dal=WED - timedelta(days=40),
                    proposta_at=WED - timedelta(days=5))
    w = await _cand(s, fam, origin, dsr=0.99)
    assert [c.ref for c in await prove_vive.ammetti(s, WED)] == [w.ref]


async def test_unanswered_proposal_expires(db_session):
    s, qs = db_session, _qs()
    _, _, c = await _in_prova(s, 5)
    now = datetime.now(UTC)
    c.stato, c.proposta_at = "proposta", now - timedelta(days=soglie.SCADENZA_PROPOSTA_GIORNI + 1)
    await s.flush()
    await giudizio.giudica(s, qs, now.astimezone(soglie.ROMA).date(), now)
    assert c.stato == "ritirata" and c.motivo == "proposta senza risposta del CEO"


def test_holdout_mean_scaled_to_the_live_position_size():
    # backtest: 4.000 over 2 symbols = 2.000 a position; live capped at 20% of 4.000 = 800
    assert giudizio.media_scalata(D(10), 2, D(20), None) == D(4)
    assert giudizio.media_scalata(D(10), 2, None, D(500)) == D("2.5")
    assert giudizio.media_scalata(D(10), 2, None, None) == D(10)
    assert giudizio.media_scalata(None, 2, D(20), None) is None


async def _status(s, ceo, ref, status, params=None, summary=None):
    from smtrading.activity.models import Decision
    det = {"ref": ref, "status": status, "strategy": "rsi_reversion", "timeframe": "1d"}
    if params is not None:
        det["params"] = params
    s.add(Decision(agent_id=ceo.id, kind="strategy", summary=summary or f"{ref} {status}", details=det))
    await s.flush()


async def test_parent_modificata_adopting_ric_blocked_on_real_until_second_period(db_session):
    """Owner 12/12: a tuning goes through exactly the same two periods as a new strategy; a «modificata» of the parent
    with the candidate's parameters (or naming the RIC) gets no shortcut to the real accounts."""
    s = db_session
    ceo, origin, fam = await _world(s)
    c = await _cand(s, fam, origin, stato="proposta", dal=datetime.now(UTC) - timedelta(days=30),
                    proposta_at=datetime.now(UTC) - timedelta(days=1))
    real = await create_portfolio(s, name=f"Reale {uuid.uuid4().hex[:6]}", initial_cash=D(1000))
    await link_real_money(s, real.id)
    sim = await create_portfolio(s, name=f"Sim {uuid.uuid4().hex[:6]}", initial_cash=D(1000))
    await regole.check_ricerca_entry(s, real, "STR-9")  # the parent as it was: not this rule's business
    await _status(s, ceo, "STR-9", "modificata", params={**RSI, "slippage_bps": 5})
    with pytest.raises(SMTError) as e:
        await regole.check_ricerca_entry(s, real, "STR-9")
    assert e.value.code == ErrorCode.FORBIDDEN and "secondo periodo" in e.value.message and c.ref in e.value.message
    req = PlaceOrderRequest(portfolio_id=real.id, symbol=SYM, side=OrderSide.buy, type=OrderType.market,
                            qty=D(1), client_order_id="STR-9", source="agent")
    with pytest.raises(SMTError):
        await _check_lab(s, req, real)  # the engine's hook
    await regole.check_ricerca_entry(s, sim, "STR-9")  # test portfolios unaffected
    sell = PlaceOrderRequest(portfolio_id=real.id, symbol=SYM, side=OrderSide.sell, type=OrderType.market,
                             qty=D(1), client_order_id="STR-9", source="agent")
    await _check_lab(s, sell, real)  # exits never checked
    # naming the RIC with other parameters: adopted too
    await _status(s, ceo, "STR-9", "modificata", params={**RSI, "buy_below": 5}, summary=f"STR-9 come {c.ref}")
    with pytest.raises(SMTError):
        await regole.check_ricerca_entry(s, real, "STR-9")
    await _ammetti_reale(s, c)
    await regole.check_ricerca_entry(s, real, "STR-9")  # second period done and the owner's yes


async def test_parent_modificata_with_other_params_is_not_adoption(db_session):
    s = db_session
    ceo, origin, fam = await _world(s)
    await _cand(s, fam, origin, stato="proposta", dal=datetime.now(UTC) - timedelta(days=30))
    real = await create_portfolio(s, name=f"Reale {uuid.uuid4().hex[:6]}", initial_cash=D(1000))
    await link_real_money(s, real.id)
    await _status(s, ceo, "STR-9", "modificata", params={**RSI, "buy_below": 5})
    await regole.check_ricerca_entry(s, real, "STR-9")


async def test_adoption_by_parent_starts_the_second_period(db_session):
    s, qs = db_session, _qs()
    ceo, _, c = await _in_prova(s, 60)
    await _round_trips(s, qs, c.portafoglio_id, 10)
    now = datetime.now(UTC)
    today = now.astimezone(soglie.ROMA).date()
    await giudizio.giudica(s, qs, today, now)
    assert c.stato == "proposta"
    await _status(s, ceo, "STR-9", "modificata", params=dict(RSI))
    await giudizio.giudica(s, qs, today, now)
    assert c.stato == "proposta" and c.approvata_at == now and "adottata come modificata di STR-9" in c.motivo
    assert c.reale_dal is None


async def test_a_night_left_in_corso_is_closed_as_interrupted_and_reported(sm):
    """Review 15/12: the `ricerca` container stopped during the night and came back after 06:30: the night stays
    «in_corso» for ever and no report went out. After the window it is marked «interrotta» and reported; a night
    of two days ago never reported (the worker was off that morning) is reported too, once."""
    older, night = date(2026, 12, 13), date(2026, 12, 14)
    morning = datetime(2026, 12, 15, 7, 45, tzinfo=soglie.ROMA).astimezone(UTC)
    async with sm() as s:
        s.add(RicercaNotte(notte=older, stato="completata", famiglie=10, combinazioni=100, avvisi=[]))
        s.add(RicercaNotte(notte=night, stato="in_corso", inizio=morning - timedelta(hours=9), avvisi=[]))
        await s.commit()
    job = RicercaJob(sm, _qs(), None, clock=lambda: morning)
    await job.tick()
    await job.tick()
    async with sm() as s:
        row = await s.get(RicercaNotte, night)
        assert row.stato == "interrotta" and row.fine is not None
        assert any("non si è chiusa" in a for a in row.avvisi)
        texts = list(await s.scalars(select(TelegramOutbox.text).where(TelegramOutbox.category == "ricerca")
                                     .order_by(TelegramOutbox.id)))
    assert len(texts) == 2 and "13/12" in texts[0] and "14/12" in texts[1]
