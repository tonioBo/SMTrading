"""Real money only with the owner's yes in the portal (owner decision 12/12/2026 23:20): the strategies of the Ricerca
notturna (RIC-n) and of the Laboratorio (LAB-n), and their copies under another ref."""

# ruff: noqa: F811  (fixtures imported, then requested)

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pyotp
import pytest
from general_view import link_real_money
from sqlalchemy import func, select
from test_admin_users import env  # noqa: F401
from test_ricerca_lavoro import (  # noqa: F401
    RSI,
    SYM,
    _cand,
    _in_prova,
    _no_closures,
    _qs,
    _round_trips,
    _settings,
    _status,
    _world,
)

from smtrading.activity.models import Decision
from smtrading.agents.models import Agent, McpAuditLog
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.consensi import service as consensi
from smtrading.consensi.models import ConsensoReale
from smtrading.engine.models import OrderSide, OrderType
from smtrading.engine.service import PlaceOrderRequest, _check_lab
from smtrading.lab.models import LabStrategy
from smtrading.portfolios.service import create_portfolio
from smtrading.ricerca import giudizio, soglie
from smtrading.telegram.models import TelegramOutbox

D = Decimal
PRONTI = {"reale_ready": True, "all_met": True, "net_pnl_eur": "80", "closed_trades": 12}
MATTEO = "matteo@example.com"
TETTO = D(500)


async def _pf(s, *, real: bool):
    p = await create_portfolio(s, name=f"P-{uuid.uuid4().hex[:8]}", initial_cash=D(1000))
    if real:
        await link_real_money(s, p.id)
    return p


async def _entra(s, p, coid, side=OrderSide.buy):
    await _check_lab(s, PlaceOrderRequest(portfolio_id=p.id, symbol=SYM, side=side, type=OrderType.market, qty=D(1),
                                          client_order_id=coid, source="agent"), p)


async def _rifiuta(s, p, coid, *words):
    with pytest.raises(SMTError) as e:
        await _entra(s, p, coid)
    assert e.value.code == ErrorCode.FORBIDDEN
    for w in words:
        assert w in e.value.message, e.value.message


async def _telegrammi(s):
    return [t for t in await s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.created_at))
            if "sì" in (t.text or "")]


async def _ric_pronta(s, *, approva=True):
    ceo, origin, fam = await _world(s)
    now = datetime.now(UTC)
    c = await _cand(s, fam, origin, stato="proposta", dal=now - timedelta(days=80),
                    proposta_at=now - timedelta(days=45), approvata_at=now - timedelta(days=40), criteri=PRONTI)
    if approva:
        await _status(s, ceo, c.ref, "approvata")
    await consensi.chiedi(s, c.ref, c.approvata_at, now, "pronta: serve il tuo sì")
    return ceo, origin, fam, c


# --- the request ----------------------------------------------------------------------------------


async def test_second_period_asks_the_owner_once_and_never_admits(db_session):
    s, qs = db_session, _qs()
    ceo, _, c = await _in_prova(s, 60)
    await _round_trips(s, qs, c.portafoglio_id, 10)
    now = datetime.now(UTC)
    today = now.astimezone(soglie.ROMA).date()
    await giudizio.giudica(s, qs, today, now)
    await _status(s, ceo, c.ref, "approvata")
    await giudizio.giudica(s, qs, today, now)
    assert await _telegrammi(s) == []
    c.approvata_at = now - timedelta(days=35)
    await s.flush()
    out = await giudizio.giudica(s, qs, today, now)
    assert any("aspetta il sì di Matteo" in x for x in out)
    assert c.reale_dal is None and not (await consensi.stato(s, c.ref)).ammessa
    await giudizio.giudica(s, qs, today, now + timedelta(minutes=5))
    [t] = await _telegrammi(s)
    assert c.ref in t.text and "conti reali" in t.text and t.source == "system:ricerca"
    st = await consensi.stato(s, c.ref)
    assert st.riga.chiesto_at == now and st.si_possibile
    await _rifiuta(s, await _pf(s, real=True), c.ref, "secondo periodo", "sì di Matteo")


# --- RIC: the yes, the no, the gate ---------------------------------------------------------------


async def test_ric_yes_opens_real_and_no_closes_it(db_session):
    s = db_session
    *_, c = await _ric_pronta(s)
    real, sim = await _pf(s, real=True), await _pf(s, real=False)
    await _entra(s, sim, c.ref)
    await _rifiuta(s, real, c.ref, "sì di Matteo")
    now = datetime.now(UTC)
    await consensi.si(s, c.ref, MATTEO, TETTO, now)
    st = await consensi.stato(s, c.ref)
    assert st.ammessa and st.riga.si_at == now and st.riga.si_da == MATTEO
    await _entra(s, real, c.ref)
    later = now + timedelta(minutes=3)
    st = await consensi.si(s, c.ref, "altro@example.com", D(750), later)  # only the amount changes
    assert st.riga.importo_eur == D(750) and st.riga.importo_at == later and st.riga.importo_da == "altro@example.com"
    assert st.ammessa and st.riga.si_at == now and st.riga.si_da == MATTEO
    await consensi.no(s, c.ref, MATTEO, now)
    st = await consensi.stato(s, c.ref)
    assert not st.ammessa and st.riga.no_at == now and st.riga.no_da == MATTEO
    await _rifiuta(s, real, c.ref, "sì di Matteo")
    await _entra(s, real, c.ref, OrderSide.sell)  # exits never blocked
    await _entra(s, sim, c.ref)
    await consensi.si(s, c.ref, MATTEO, TETTO, now)  # he may change his mind
    await _entra(s, real, c.ref)


async def test_lowercase_refs_do_not_skip_the_gate(db_session):
    s = db_session
    _, _, _, c = await _ric_pronta(s)
    await _lab(s, "LAB-1", "new", "new_reale")
    real = await _pf(s, real=True)
    for ref in (c.ref.lower(), "lab-1"):
        with pytest.raises(SMTError, match="Matteo"):
            await _check_lab(s, PlaceOrderRequest(portfolio_id=real.id, symbol=SYM, side=OrderSide.buy, qty=D(1),
                                                  type=OrderType.market, client_order_id=ref, source="agent"), real)


async def test_ric_reale_dal_alone_opens_nothing(db_session):
    s = db_session
    *_, c = await _ric_pronta(s)
    c.reale_dal = datetime.now(UTC)
    await s.flush()
    await _rifiuta(s, await _pf(s, real=True), c.ref, "sì di Matteo")


@pytest.mark.parametrize("caso", ["non_chiesta", "criteri", "revocata", "ritirata", "in_prova"])
async def test_ric_yes_refused_when_not_ready_or_not_approved(db_session, caso):
    s = db_session
    ceo, _, _, c = await _ric_pronta(s)
    if caso == "non_chiesta":
        await s.delete((await consensi.stato(s, c.ref)).riga)
    elif caso == "criteri":
        c.criteri = {**PRONTI, "reale_ready": False}
    elif caso == "revocata":
        await _status(s, ceo, c.ref, "revocata")
    elif caso == "ritirata":
        c.stato = "ritirata"
    else:
        c.stato = "in_prova"
    await s.flush()
    with pytest.raises(SMTError) as e:
        await consensi.si(s, c.ref, MATTEO, TETTO, datetime.now(UTC))
    assert e.value.code == ErrorCode.INVALID_ORDER and c.ref in e.value.message
    assert not (await consensi.stato(s, c.ref)).ammessa


async def test_ric_yes_falls_with_the_ceo_approval(db_session):
    s = db_session
    ceo, _, _, c = await _ric_pronta(s)
    await consensi.si(s, c.ref, MATTEO, TETTO, datetime.now(UTC))
    real = await _pf(s, real=True)
    await _entra(s, real, c.ref)
    await _status(s, ceo, c.ref, "sospesa")  # at once, before the next judgement
    await _rifiuta(s, real, c.ref)


async def test_ric_modified_by_the_ceo_is_not_the_tested_one(db_session):
    s = db_session
    ceo, _, _, c = await _ric_pronta(s)
    await consensi.si(s, c.ref, MATTEO, TETTO, datetime.now(UTC))
    real = await _pf(s, real=True)
    await _status(s, ceo, c.ref, "modificata", params={**RSI, "slippage_bps": 5})  # the same rules
    await _entra(s, real, c.ref)
    await _status(s, ceo, c.ref, "modificata", params={**RSI, "buy_below": 5})
    await _rifiuta(s, real, c.ref)


async def test_unknown_refs(db_session):
    s = db_session
    for ref in ("RIC-99999", "LAB-99999", "STR-1"):
        with pytest.raises(SMTError) as e:
            await consensi.si(s, ref, MATTEO, TETTO, datetime.now(UTC))
        assert e.value.code == ErrorCode.NOT_FOUND
        with pytest.raises(SMTError) as e:
            await consensi.no(s, ref, MATTEO, datetime.now(UTC))
        assert e.value.code == ErrorCode.NOT_FOUND
        assert not (await consensi.stato(s, ref)).ammessa


# --- the parent and the copies --------------------------------------------------------------------


async def test_parent_adopting_waits_for_the_yes(db_session):
    s = db_session
    ceo, _, _, c = await _ric_pronta(s, approva=False)
    real = await _pf(s, real=True)
    await _entra(s, real, "STR-9")
    await _status(s, ceo, "STR-9", "modificata", params=dict(RSI))
    await _rifiuta(s, real, "STR-9", "sì di Matteo", c.ref)
    await consensi.si(s, c.ref, MATTEO, TETTO, datetime.now(UTC))
    await _entra(s, real, "STR-9")


async def test_parent_stays_closed_after_a_second_trivial_decision(db_session):
    """The whole approval counts, not its last decision only."""
    s = db_session
    ceo, *_ = await _ric_pronta(s, approva=False)
    real = await _pf(s, real=True)
    await _status(s, ceo, "STR-9", "modificata", params=dict(RSI))
    await _status(s, ceo, "STR-9", "modificata")
    await _rifiuta(s, real, "STR-9", "sì di Matteo")
    await _status(s, ceo, "STR-9", "modificata", params={**RSI, "buy_below": 5})  # back to its own rules
    await _entra(s, real, "STR-9")


async def _copia(s, ceo, ref="STR-50", *, status="approvata", symbols=(SYM,), summary=None, **det):
    s.add(Decision(agent_id=ceo.id, kind="strategy", summary=summary or f"{ref} {status}", symbols=list(symbols),
                   details={"ref": ref, "status": status, "strategy": "rsi_reversion", "timeframe": "1d", **det}))
    await s.flush()


async def test_new_ref_with_the_same_rules_is_a_copy(db_session):
    s = db_session
    ceo, _, _, c = await _ric_pronta(s)
    real, sim = await _pf(s, real=True), await _pf(s, real=False)
    await _copia(s, ceo, params=dict(RSI))
    await _rifiuta(s, real, "STR-50", "sì di Matteo", c.ref)
    await _entra(s, sim, "STR-50")
    await _entra(s, real, "STR-50", OrderSide.sell)
    await _status(s, ceo, "STR-50", "sospesa")  # a copy stays a copy
    await _rifiuta(s, real, "STR-50", c.ref)
    await consensi.si(s, c.ref, MATTEO, TETTO, datetime.now(UTC))
    await _entra(s, real, "STR-50")


async def test_new_ref_naming_the_candidate_is_a_copy(db_session):
    s = db_session
    ceo, _, _, c = await _ric_pronta(s)
    await _copia(s, ceo, params={**RSI, "buy_below": 7}, summary=f"Nuova strategia da {c.ref}")
    await _rifiuta(s, await _pf(s, real=True), "STR-50", "sì di Matteo", c.ref)


async def test_new_ref_copying_through_a_backtest(db_session):
    from smtrading.backtest.models import Backtest
    s = db_session
    ceo, _, _, c = await _ric_pronta(s)
    bt = Backtest(strategy="rsi_reversion", params=dict(RSI), symbols=[SYM], timeframe="1d",
                  start=datetime(2022, 1, 3, tzinfo=UTC), end=datetime(2025, 11, 28, tzinfo=UTC),
                  initial_cash=D(4000))
    s.add(bt)
    await s.flush()
    s.add(Decision(agent_id=ceo.id, kind="strategy", summary="STR-51 approvata",
                   details={"ref": "STR-51", "status": "approvata", "backtest_id": str(bt.id)}))
    await s.flush()
    await _rifiuta(s, await _pf(s, real=True), "STR-51", c.ref)


async def test_other_strategies_are_not_copies(db_session):
    s = db_session
    ceo, *_ = await _ric_pronta(s)
    real = await _pf(s, real=True)
    await _copia(s, ceo, "STR-60", params={**RSI, "buy_below": 7})  # other rules
    await _copia(s, ceo, "STR-61", params=dict(RSI), symbols=("KO",))  # other symbols
    await _copia(s, ceo, "STR-62", params=dict(RSI), timeframe="15m")  # intraday
    for ref in ("STR-60", "STR-61", "STR-62", "STR-63", None):
        await _entra(s, real, ref)


async def test_strategy_approved_before_the_candidate_is_not_a_copy(db_session):
    s = db_session
    ceo, _, _, c = await _ric_pronta(s)
    await _copia(s, ceo, params=dict(RSI))
    c.in_attesa_dal = datetime.now(UTC) + timedelta(days=1)
    await s.flush()
    await _entra(s, await _pf(s, real=True), "STR-50")


# --- LAB ------------------------------------------------------------------------------------------


async def _lab(s, ref="LAB-1", *stati, at=None):
    ceo = await s.scalar(select(Agent).where(Agent.name == "CEO"))
    if ceo is None:
        ceo = Agent(name="CEO", token_prefix=uuid.uuid4().hex[:8], token_hash="x")
        s.add(ceo)
    if await s.scalar(select(LabStrategy).where(LabStrategy.ref == ref)) is None:
        s.add(LabStrategy(ref=ref, code=f"# {ref}", sha256=uuid.uuid4().hex * 2, declaration={
            "universe": [SYM], "description": "una strategia di prova del laboratorio"}))
    await s.flush()
    for i, st in enumerate(stati):
        s.add(Decision(agent_id=ceo.id, kind="strategy", summary=f"{ref} {st}", details={"ref": ref, "status": st},
                       created_at=(at or datetime.now(UTC)) + timedelta(seconds=i)))
        await s.flush()
    return ceo


async def test_lab_new_reale_is_only_a_request(db_session):
    s = db_session
    await _lab(s, "LAB-1", "new", "new_reale")
    real, sim = await _pf(s, real=True), await _pf(s, real=False)
    await _entra(s, sim, "LAB-1")
    await _rifiuta(s, real, "LAB-1", "sì di Matteo")
    now = datetime.now(UTC)
    assert await consensi.chiedi_lab(s, now) == ["LAB-1"]
    assert await consensi.chiedi_lab(s, now) == []
    [t] = await _telegrammi(s)
    assert "LAB-1" in t.text and "conti reali" in t.text and t.source == "system:lab"
    await _rifiuta(s, real, "LAB-1", "sì di Matteo")
    await consensi.si(s, "LAB-1", MATTEO, TETTO, now)
    await _entra(s, real, "LAB-1")
    await consensi.no(s, "LAB-1", MATTEO, now)
    await _rifiuta(s, real, "LAB-1", "sì di Matteo")
    await _entra(s, real, "LAB-1", OrderSide.sell)
    await _entra(s, sim, "LAB-1")


@pytest.mark.parametrize("dopo", ["new", "ritirata", "respinta"])
async def test_lab_yes_ends_with_new_reale_and_a_new_one_needs_a_new_yes(db_session, dopo):
    s = db_session
    t0 = datetime.now(UTC) - timedelta(hours=3)
    await _lab(s, "LAB-1", "new", "new_reale", at=t0)
    await consensi.chiedi_lab(s, t0 + timedelta(minutes=5))
    await consensi.si(s, "LAB-1", MATTEO, TETTO, t0 + timedelta(minutes=6))
    real = await _pf(s, real=True)
    await _entra(s, real, "LAB-1")
    await _lab(s, "LAB-1", dopo, at=t0 + timedelta(hours=1))
    await _rifiuta(s, real, "LAB-1")
    with pytest.raises(SMTError) as e:
        await consensi.si(s, "LAB-1", MATTEO, TETTO, datetime.now(UTC))
    assert e.value.code == ErrorCode.INVALID_ORDER
    await _lab(s, "LAB-1", "new_reale", at=t0 + timedelta(hours=2))
    await _rifiuta(s, real, "LAB-1", "sì di Matteo")
    assert await consensi.chiedi_lab(s, datetime.now(UTC)) == ["LAB-1"]
    assert len(await _telegrammi(s)) == 2
    await consensi.si(s, "LAB-1", MATTEO, TETTO, datetime.now(UTC))
    await _entra(s, real, "LAB-1")


async def test_lab_second_new_reale_decision_keeps_the_yes(db_session):
    """The CEO changing only where it is used (still new_reale) is the same request."""
    s = db_session
    t0 = datetime.now(UTC) - timedelta(hours=3)
    await _lab(s, "LAB-1", "new", "new_reale", at=t0)
    await consensi.si(s, "LAB-1", MATTEO, TETTO, t0 + timedelta(minutes=1))
    await _lab(s, "LAB-1", "new_reale", at=t0 + timedelta(hours=1))
    await _entra(s, await _pf(s, real=True), "LAB-1")


async def test_copies_of_a_lab_strategy(db_session):
    s = db_session
    ceo = await _lab(s, "LAB-1", "new", "new_reale")
    real, sim = await _pf(s, real=True), await _pf(s, real=False)
    await _copia(s, ceo, "STR-70", params={"period": 3}, summary="Come LAB-1 ma mia")
    await _copia(s, ceo, "STR-71", strategy="lab", lab_ref="LAB-1", params={})
    await _copia(s, ceo, "STR-72", strategy="lab", params={})  # code of the Laboratorio, not said which
    for ref in ("STR-70", "STR-71", "STR-72"):
        await _rifiuta(s, real, ref, "sì di Matteo")
        await _entra(s, sim, ref)
        await _entra(s, real, ref, OrderSide.sell)
    await consensi.si(s, "LAB-1", MATTEO, TETTO, datetime.now(UTC))
    await _entra(s, real, "STR-70")
    await _entra(s, real, "STR-71")
    await _rifiuta(s, real, "STR-72", "Laboratorio")


# --- the portal -----------------------------------------------------------------------------------


async def _admin(env):
    secret = pyotp.random_base32()
    email, _ = await env.add_user("admin", totp_secret=secret)
    return email, secret, await env.client(email, totp=await env.code(secret))


async def _pronta_db(env) -> str:
    async with env.sm() as s:
        *_, c = await _ric_pronta(s)
        await _lab(s, "LAB-1", "new", "new_reale")
        await s.commit()
        return c.ref


async def test_api_yes_needs_admin_and_totp(env):
    ref = await _pronta_db(env)
    viewer, _ = await env.add_user("viewer")
    v = await env.client(viewer)
    assert (await v.post(f"/api/conti-reali/{ref}/si", json={"totp": "123456", "importo_eur": "500"})).status_code == 403
    assert (await v.post(f"/api/conti-reali/{ref}/no")).status_code == 403
    plain, _ = await env.add_user("admin")
    r = await (await env.client(plain)).post(f"/api/conti-reali/{ref}/si", json={"totp": "123456", "importo_eur": "500"})
    assert r.status_code == 403 and r.json()["details"]["field"] == "totp"
    email, secret, a = await _admin(env)
    for body in ({"importo_eur": "500"}, {"totp": "000000", "importo_eur": "500"}):
        r = await a.post(f"/api/conti-reali/{ref}/si", json=body)
        assert r.status_code == 403 and r.json()["details"]["field"] == "totp", r.text
    async with env.sm() as s:
        assert not (await consensi.stato(s, ref)).ammessa
    for importo in (None, "", "0", "-5", "abc", "NaN", "Infinity", "10.005"):  # no default; before the code is used
        r = await a.post(f"/api/conti-reali/{ref}/si", json={"totp": "000000", "importo_eur": importo})
        assert r.status_code == 400 and r.json()["details"]["field"] == "importo_eur", (importo, r.text)
    for x in (ref, "LAB-1"):
        r = await a.post(f"/api/conti-reali/{x}/si", json={"totp": await env.code(secret), "importo_eur": "500"})
        assert r.status_code == 200 and r.json()["stato"] == "si" and r.json()["deciso_da"] == email, r.text
        assert Decimal(r.json()["importo_eur"]) == D(500)
        r = await a.post(f"/api/conti-reali/{x}/si", json={"importo_eur": "900"})  # a new amount: a new code
        assert r.status_code == 403, r.text
        r = await a.post(f"/api/conti-reali/{x}/si", json={"importo_eur": "900", "totp": await env.code(secret)})
        assert r.status_code == 200 and Decimal(r.json()["importo_eur"]) == D(900), r.text
        async with env.sm() as s:
            assert (await consensi.stato(s, x)).ammessa
        r = await a.post(f"/api/conti-reali/{x}/no")  # safer: no code
        assert r.status_code == 200 and r.json()["stato"] == "no", r.text
        async with env.sm() as s:
            assert not (await consensi.stato(s, x)).ammessa
    async with env.sm() as s:
        rows = (await s.scalars(select(McpAuditLog).where(McpAuditLog.method.like("admin:conti_reali%"))
                                .order_by(McpAuditLog.id))).all()
    assert [(r.method, r.params["ref"]) for r in rows] == [
        ("admin:conti_reali.si", ref), ("admin:conti_reali.importo", ref), ("admin:conti_reali.no", ref),
        ("admin:conti_reali.si", "LAB-1"), ("admin:conti_reali.importo", "LAB-1"), ("admin:conti_reali.no", "LAB-1")]
    assert rows[1].params["importo_eur"] == "900.00" and rows[1].params["prima_eur"] == "500.00"
    assert all(r.params["by"] == email and "totp" not in r.params for r in rows)


async def test_api_errors_and_views(env):
    ref = await _pronta_db(env)
    _, secret, a = await _admin(env)
    r = await a.post("/api/conti-reali/STR-1/si", json={"totp": await env.code(secret), "importo_eur": "500"})
    assert r.status_code == 404
    page = (await a.get("/api/ricerca")).json()
    [c] = [x for x in page["in_prova"] if x["ref"] == ref]
    assert c["consenso"]["stato"] == "attesa" and c["consenso"]["si_possibile"] is True and c["reale_dal"] is None
    lab = (await a.get("/api/lab")).json()
    [x] = [x for x in lab["strategies"] if x["ref"] == "LAB-1"]
    assert x["consenso"]["stato"] == "attesa" and x["consenso"]["si_possibile"] is True
    await a.post("/api/conti-reali/LAB-1/si", json={"totp": await env.code(secret), "importo_eur": "500"})
    lab = (await a.get("/api/lab")).json()
    [x] = [x for x in lab["strategies"] if x["ref"] == "LAB-1"]
    assert x["consenso"]["stato"] == "si"
    async with env.sm() as s:
        assert await s.scalar(select(func.count()).select_from(ConsensoReale)) == 2
        c = await s.scalar(select(giudizio.RicercaCandidata).where(giudizio.RicercaCandidata.ref == ref))
        c.criteri = {**PRONTI, "reale_ready": False}
        await s.commit()
    r = await a.post(f"/api/conti-reali/{ref}/si", json={"totp": await env.code(secret), "importo_eur": "500"})
    assert r.status_code == 400 and "criteri" in r.json()["message"]


async def test_agents_see_the_state_without_the_owner_email(db_session):
    s = db_session
    *_, c = await _ric_pronta(s)
    await consensi.si(s, c.ref, MATTEO, TETTO, datetime.now(UTC))
    from smtrading.ricerca import vista
    agents = await vista.panoramica(s, portale=False)
    [x] = [x for x in agents["in_prova"] if x["ref"] == c.ref]
    assert x["consenso"]["stato"] == "si" and MATTEO not in str(agents)


def test_no_tool_or_agent_module_writes_the_yes():
    """Only the portal's route may call `consensi.si` / `consensi.no`."""
    import re
    from pathlib import Path

    import smtrading
    root = Path(smtrading.__file__).parent
    hits = {p.relative_to(root).as_posix() for p in root.rglob("*.py")
            if re.search(r"consensi\.(si|no)\(|consensi\.service import .*\b(si|no)\b|\bsi_at\s*=", p.read_text("utf-8"))}
    assert hits == {"admin/routes_consensi.py"}
