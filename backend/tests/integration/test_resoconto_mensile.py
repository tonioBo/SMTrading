"""The monthly report on a real database: the PDF's numbers are those of `GET /api/reports/period`, real and simulated
apart, a month with nothing, no model, the job once per month with one message, the page's API, the migration."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

import asyncio
import io
import json
import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from general_view import link_real_money
from pypdf import PdfReader
from sqlalchemy import func, select, text, update
from test_admin_users import env  # noqa: F401

from smtrading.agents.models import McpAuditLog
from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.events import discard_post_commit
from smtrading.goals.models import BenchmarkSnapshot
from smtrading.instruments.market_hours import session_on
from smtrading.instruments.models import Instrument
from smtrading.jobs.runs import job_done
from smtrading.ledger.models import Journal
from smtrading.marketdata.types import Bar
from smtrading.newsllm import settings as gpu_settings
from smtrading.paperclip.models import AgentCostDay
from smtrading.portfolios.service import create_portfolio, deposit
from smtrading.reports.pdf import money, pct, signed_money
from smtrading.resoconto import commento, servizio
from smtrading.resoconto import job as rjob
from smtrading.resoconto.dati import mese
from smtrading.resoconto.guasti import MOTIVI
from smtrading.resoconto.models import ResocontoMensile
from smtrading.risk.models import EquitySnapshot, SnapshotKind, TradingHalt
from smtrading.telegram.config import TelegramConfig, save_config
from smtrading.telegram.models import TelegramOutbox
from smtrading.useractivity.catalog import ROUTE_ACTIONS

ROME = ZoneInfo("Europe/Rome")
OGGI = datetime.now(ROME).date()
M = mese("scorso", OGGI)
INIZIO = datetime.combine(M.inizio, time(), tzinfo=ROME).astimezone(UTC)
#: the 1st of this month, 07:35 in Rome
MATTINA = datetime.combine(OGGI.replace(day=1), time(7, 35), tzinfo=ROME).astimezone(UTC)


def _text(raw: bytes) -> str:
    return re.sub(r"\s+", " ", " ".join(p.extract_text() for p in PdfReader(io.BytesIO(raw)).pages))


def _snap(pid, giorni: float, equity: str) -> EquitySnapshot:
    return EquitySnapshot(portfolio_id=pid, ts=INIZIO + timedelta(days=giorni), kind=SnapshotKind.periodic,
                          equity_eur=D(equity), cash_eur=D(equity), exposure_eur=D(0), margin_used_eur=D(0))


def _chiusure(env, *simboli, senza=()) -> None:
    """Daily bars on the sessions of each index's exchange, from 10 days before the month to its end."""
    for sym in simboli:
        giorni = [M.inizio + timedelta(days=n) for n in range(-10, 31)]
        giorni = [g for g in giorni if g <= M.fine and g not in senza and session_on(MERCATI[sym], g)]
        env.qs.set_bars(sym, [Bar(datetime.combine(g, time(), tzinfo=UTC), D(1), D(1), D(1), D(100 + i), D(1))
                              for i, g in enumerate(giorni)])


MERCATI = {"SPY": "NYSE", "QQQ": "NASDAQ", "VWCE.DE": "XETRA"}


async def _conti(env, punti: bool = True, indici: bool = True) -> None:
    async with env.sm() as s:
        for sym, mercato in MERCATI.items():
            if await s.get(Instrument, sym) is None:
                s.add(Instrument(symbol=sym, name=sym, asset_class="us_equity", market=mercato, currency="EUR"))
            else:
                await s.execute(update(Instrument).where(Instrument.symbol == sym).values(
                    currency="EUR", market=mercato))
        await s.commit()
    if indici:
        _chiusure(env, *MERCATI)
    env.qs.set_fx("USD", "EUR", D("0.9"))
    async with env.sm() as s:
        reale = await create_portfolio(s, name="Conto Vero", initial_cash=D(0))
        finto = await create_portfolio(s, name="Conto Finto", initial_cash=D(5000))
        discard_post_commit(s)
        await link_real_money(s, reale.id)
        if punti:
            s.add_all([_snap(reale.id, 0.5, "1000"), _snap(reale.id, 10, "980"), _snap(reale.id, 20, "1042.37"),
                       _snap(finto.id, 0.5, "5000"), _snap(finto.id, 20, "5555.55")])
            s.add(AgentCostDay(day=M.inizio, paperclip_agent_id="pc-1", paperclip_agent_name="Agente Prova",
                               api_usd=D("2.00"), subscription_usd=D("18.00"), other_usd=D(0), runs=3))
            s.add(TradingHalt(scope="global", active=False, reason="Prova di blocco", set_by="prova", set_at=INIZIO + timedelta(days=3),
                              cleared_at=INIZIO + timedelta(days=4)))
        await s.commit()


async def _versa(env, importo: str, valuta: str) -> None:
    """A deposit on the real account on day 10 of the month."""
    async with env.sm() as s:
        pid = await s.scalar(text("select id from portfolios where name = 'Conto Vero'"))
        j = await deposit(s, pid, D(importo), valuta, author_id="test")
        discard_post_commit(s)
        await s.execute(text("SET LOCAL session_replication_role = replica"))  # the ledger is immutable: only here
        await s.execute(update(Journal).where(Journal.id == j.id).values(created_at=INIZIO + timedelta(days=9.5)))
        await s.commit()


async def _prepara(env, m=M, now=None):
    return await servizio.prepara(env.sm, None, env.qs, m, now or datetime.now(UTC), ROME)


async def _outbox(sm):
    async with sm() as s:
        return (await s.scalars(select(TelegramOutbox).where(TelegramOutbox.category == "monthly"))).all()


async def test_the_pdf_says_the_numbers_of_the_portals_api(env):
    await _conti(env)
    admin, _ = await env.add_user("admin")
    c = await env.client(admin)
    p = await _prepara(env)  # first: it reads the indices' closes
    api = (await c.get(f"/api/reports/period?from={M.inizio}&to={M.fine}")).json()
    t, d = api["total"], p.dati
    assert [x["name"] for x in api["portfolios"]] == ["Conto Vero"] == [x["name"] for x in d["portfolios"]]
    for k in ("start_eur", "end_eur", "change_eur", "flows_eur", "return_pct"):
        assert D(t[k]) == d["total"][k], k
    assert D(t["change_eur"]) == D("42.37")
    # the chart ends on the printed result
    assert (d["total"]["curve"][-1]["change_eur"], d["total"]["curve"][-1]["return_pct"]) == (
        d["total"]["change_eur"], d["total"]["return_pct"])
    assert D(api["agent_costs"]["cost_usd"]) == D(20)  # still in the portal's report, never in this one
    spy = next(b for b in api["benchmarks"] if b["symbol"] == "SPY")
    testo = _text(p.pdf)
    for s in (signed_money(D(t["change_eur"])), pct(D(t["return_pct"])), money(D(t["end_eur"])),
              pct(D(spy["change_pct"])), "Prova di blocco"):
        assert s in testo, s
    assert "agent" not in testo.lower() and not {"costi", "agent_costs"} & set(d)
    # the simulated one only on its own page
    pagine = [x.extract_text() for x in PdfReader(io.BytesIO(p.pdf)).pages]
    assert [i for i, x in enumerate(pagine) if "Conto Finto" in x] == [len(pagine) - 1]
    assert "Conto Vero" not in pagine[-1] and [x["name"] for x in d["simulati"]["portfolios"]] == ["Conto Finto"]
    assert "555,55" not in " ".join(pagine[:-1])


async def test_a_month_without_anything_and_no_model_still_gives_a_pdf(env):
    await _conti(env, punti=False)
    p = await _prepara(env)
    assert p.dati["commento"]["fonte"] == commento.FISSE and p.dati["commento"]["modello"] is None
    testo = _text(p.pdf)
    assert "Nessuna operazione chiusa nel mese" in testo and "n.d." in testo


@pytest.mark.parametrize("risposta", ["buona", "inventata", "muto"])
async def test_the_model_only_chooses_ready_sentences(env, monkeypatch, risposta):
    from contextlib import asynccontextmanager

    from smtrading.newsllm.client import LlmUnavailable

    await _conti(env)
    modelli = []

    async def chat(body):
        modelli.append(body["model"])
        if risposta == "muto":
            raise LlmUnavailable("giù")
        return json.dumps({"scelte": ["valore"] if risposta == "buona" else ["compra NVDA"]}), 0.1

    _modello_finto(monkeypatch, asynccontextmanager, chat)
    model = await _scegli_modello(env)
    com = (await _prepara(env)).dati["commento"]
    assert set(modelli) == {model} and com["modello"] == model and "42,37 €" in com["testo"]
    if risposta == "buona":
        assert com["fonte"] == commento.MODELLO and "1.042,37 €" in com["testo"]
    else:
        assert com["fonte"] == commento.FISSE and "NVDA" not in com["testo"]
        assert "non raggiungibile" in com["esito"] if risposta == "muto" else com["esito"].startswith("scartato")
        assert len(modelli) == (1 if risposta == "muto" else 2)


def _modello_finto(monkeypatch, asynccontextmanager, chat) -> None:
    @asynccontextmanager
    async def use_source(prep, sm, redis):
        assert prep.config["timeout_s"] == commento.TIMEOUT_S
        yield SimpleNamespace(chat=chat)

    monkeypatch.setattr(commento.gateway, "use_source", use_source)


async def _scegli_modello(env) -> str:
    async with env.sm() as s:
        await gpu_settings.save_switches(s, {"modello": True})
        model = (await gpu_settings.load_models(s))["classificazione"]
        await gpu_settings.save_models(s, {"resoconto_mensile": model})
        await s.commit()
    return model


async def _telegram(env) -> None:
    async with env.sm() as s:
        await save_config(s, TelegramConfig(bot_token="123:abc", chat_id="-1", enabled=True))
        await s.commit()


async def _accendi(env) -> None:
    async with env.sm() as s:
        await gpu_settings.save_switches(s, {"resoconto_mensile": True})
        await s.commit()


def _job(env, now):
    return rjob.ResocontoMensileJob(env.sm, None, env.qs, clock=lambda: now, tz="Europe/Rome")


async def _righe(env) -> int:
    async with env.sm() as s:
        return await s.scalar(select(func.count()).select_from(ResocontoMensile))


async def test_the_job_is_off_by_default_and_works_only_the_first_mornings(env):
    await _conti(env)
    await _telegram(env)
    assert await _job(env, MATTINA).tick() == "spento"
    await _accendi(env)
    assert await _job(env, MATTINA - timedelta(minutes=10)).tick() == "fuori orario"
    assert await _job(env, MATTINA + timedelta(days=3)).tick() == "fuori orario"
    assert await _righe(env) == 0 and await _outbox(env.sm) == []


async def test_two_workers_and_a_restart_send_one_message(env):
    await _conti(env)
    await _telegram(env)
    await _accendi(env)
    await asyncio.gather(_job(env, MATTINA).tick(), _job(env, MATTINA).tick())
    assert await _job(env, MATTINA + timedelta(hours=1)).tick() == "già fatto"
    out = await _outbox(env.sm)
    assert len(out) == 1 and await _righe(env) == 1
    assert M.nome in out[0].text and "+42,37 €" in out[0].text and "agent" not in out[0].text and "Resoconti mensili" in out[0].text


async def test_telegram_not_ready_the_pdf_stays_and_the_message_follows(env):
    await _conti(env)
    await _accendi(env)
    assert await _job(env, MATTINA).tick() == "preparato"
    assert await _job(env, MATTINA).tick() == "telegram non pronto"
    async with env.sm() as s:
        assert await job_done(s, rjob.JOB, M.chiave) and not await job_done(s, rjob.JOB_AVVISO, M.chiave)
    await _telegram(env)
    assert await _job(env, MATTINA + timedelta(minutes=5)).tick() == "avvisato"
    assert len(await _outbox(env.sm)) == 1 and await _righe(env) == 1


async def test_a_failure_is_told_and_tried_again_ever_later_without_the_model(env, monkeypatch):
    from contextlib import asynccontextmanager

    await _conti(env)
    await _telegram(env)
    await _accendi(env)
    vera, disegni, domande = servizio.render_pdf, [], []

    async def chat(body):
        domande.append(1)
        return json.dumps({"scelte": ["valore"]}), 0.1

    _modello_finto(monkeypatch, asynccontextmanager, chat)
    await _scegli_modello(env)

    def rotta(d):
        disegni.append(1)
        raise RuntimeError("rotto")

    monkeypatch.setattr(servizio, "render_pdf", rotta)
    errori = 0
    for n in range(13):  # an hour of passes, each by a new process
        try:
            assert "errore" in await _job(env, MATTINA + timedelta(minutes=5 * n)).tick()
        except RuntimeError:
            errori += 1
    assert errori == len(disegni) == 4  # at 0, 5, 15, 35 minutes (then 75)
    assert domande == []
    async with env.sm() as s:
        assert (await servizio.load_stato(s))["esito"] == "errore"
    assert await _righe(env) == 0 and await _outbox(env.sm) == []
    monkeypatch.setattr(servizio, "render_pdf", vera)
    assert await _job(env, MATTINA + timedelta(minutes=80)).tick() == "avvisato"
    assert domande == [1]
    async with env.sm() as s:
        assert (await servizio.load_stato(s))["esito"] == "ok"


@pytest.mark.parametrize("manca", ["cambio", "indice", "ultima chiusura"])
async def test_missing_data_are_waited_for_then_one_complete_message(env, manca):
    await _conti(env, indici=False)
    await _telegram(env)
    await _accendi(env)
    if manca == "cambio":  # needed by a deposit in dollars
        await _versa(env, "100", "USD")
        env.qs._fx.clear()
    ultima = next(M.fine - timedelta(days=n) for n in range(9) if session_on("XETRA", M.fine - timedelta(days=n)))
    _chiusure(env, "SPY", "QQQ", *(["VWCE.DE"] if manca == "cambio" else []))
    if manca == "ultima chiusura":
        _chiusure(env, "VWCE.DE", senza=(ultima,))
    for _ in range(2):  # two workers, or a restart
        esito = await _job(env, MATTINA).tick()
        assert esito.startswith("in attesa") and ("risultato dei conti reali" if manca == "cambio" else "VWCE") in esito
    assert await _righe(env) == 0 and await _outbox(env.sm) == []
    async with env.sm() as s:
        assert (await servizio.load_stato(s))["esito"] == "attesa"
    env.qs.set_fx("USD", "EUR", D("0.9"))
    _chiusure(env, *MERCATI)
    for n in (1, 2, 3):
        await _job(env, MATTINA + timedelta(hours=n)).tick()
    out = await _outbox(env.sm)
    assert len(out) == 1 and ("−47,63 €" if manca == "cambio" else "+42,37 €") in out[0].text and "ancora" not in out[0].text


async def test_on_the_last_morning_the_pdf_goes_out_telling_what_is_missing(env):
    await _conti(env, indici=False)
    _chiusure(env, "SPY", "QQQ")
    await _telegram(env)
    await _accendi(env)
    for ore in (0, 1, 10, 24, 47):
        assert (await _job(env, MATTINA + timedelta(hours=ore)).tick()).startswith("in attesa")
    assert await _outbox(env.sm) == []
    for ore in (48, 49):
        await _job(env, MATTINA + timedelta(hours=ore)).tick()
    out = await _outbox(env.sm)
    assert len(out) == 1 and "l'indice VWCE" in out[0].text
    async with env.sm() as s:
        riga = await s.scalar(select(ResocontoMensile))
        assert riga.sintesi["manca"] == ["l'indice VWCE"]
        assert "INCOMPLETO" in _text(await s.scalar(select(ResocontoMensile.pdf)))


async def test_december_the_german_index_uses_the_close_of_the_30th(env):
    """Xetra is closed on 31/12: the last close is used and dated, nothing is missing; the goals' rule is unchanged."""
    from smtrading.goals.benchmark import benchmark_change
    from smtrading.goals.periods import Period

    dic = mese("scorso", date(2027, 1, 1))
    giorni = [date(2026, 11, 20) + timedelta(days=n) for n in range(42)]
    await _conti(env, punti=False, indici=False)
    for sym, mercato in MERCATI.items():
        env.qs.set_bars(sym, [Bar(datetime.combine(g, time(), tzinfo=UTC), D(1), D(1), D(1), D(100 + i), D(1))
                              for i, g in enumerate(g for g in giorni if session_on(mercato, g))])
    now = datetime(2027, 1, 1, 6, 30, tzinfo=UTC)
    p = await _prepara(env, dic, now)
    per = {b["label"]: b for b in p.dati["benchmarks"]}
    assert (per["VWCE"]["as_of"], per["SPY"]["as_of"]) == (date(2026, 12, 30), date(2026, 12, 31))
    assert per["VWCE"]["change_pct"] is not None and p.dati["manca"] == []
    assert "30/12/2026" in _text(p.pdf) and "Dati non disponibili" not in _text(p.pdf)
    async with env.sm() as s:
        assert await benchmark_change(s, "VWCE.DE", Period(dic.inizio, dic.fine), now, ROME) is None


async def test_what_went_wrong_is_counted_on_the_real_accounts_of_the_month_only(env):
    from smtrading.activity.models import Activity, Decision
    from smtrading.agents.service import create_agent
    from smtrading.engine.models import Order
    from smtrading.resoconto.guasti import guasti

    await _conti(env, punti=False)
    fine = datetime.combine(M.fine + timedelta(days=1), time(), tzinfo=ROME).astimezone(UTC)
    dentro, prima = INIZIO + timedelta(days=2), INIZIO - timedelta(seconds=1)
    async with env.sm() as s:
        vero = await s.scalar(text("select id from portfolios where name = 'Conto Vero'"))
        finto = await s.scalar(text("select id from portfolios where name = 'Conto Finto'"))
        agente, _ = await create_agent(s, "Rischio prova")
        await s.flush()

        def ordine(pid, stato, codice, quando):
            return Order(portfolio_id=pid, symbol="SPY", side="buy", type="market", qty=D(1), status=stato,
                         reject_code=codice, created_at=quando)

        s.add_all([
            ordine(vero, "rejected", "TRADING_HALTED", dentro), ordine(vero, "rejected", "TRADING_HALTED", INIZIO),
            ordine(vero, "rejected", "STALE_QUOTE", dentro), ordine(vero, "rejected", None, dentro),
            ordine(vero, "filled", None, dentro), ordine(vero, "canceled", None, dentro),
            ordine(finto, "rejected", "STALE_QUOTE", dentro), ordine(vero, "rejected", "STALE_QUOTE", prima),
            ordine(vero, "rejected", "STALE_QUOTE", fine)])
        for tipo, pid, quando in (("veto", vero, dentro), ("veto", vero, dentro), ("approval", vero, dentro),
                                  ("veto", finto, dentro), ("veto", vero, prima)):
            s.add(Decision(agent_id=agente.id, kind=tipo, portfolio_id=pid, summary=tipo, details={},
                           created_at=quando))
        for tipo, testo, dati_, pid in (("kill_switch", "acceso", {"on": True}, None),
                                        ("kill_switch", "spento", {"on": False}, None),
                                        ("live.unreachable", "broker giù", {}, vero),
                                        ("live.unreachable", "altro conto", {}, finto)):
            s.add(Activity(type=tipo, level="warning", summary=testo, data=dati_, portfolio_id=pid, ts=dentro))
        # a snapshot every 5 minutes, then nothing for 2 hours and 10 minutes; 30 minutes are not a hole
        for minuti in (0, 5, 35, 165, 170):
            s.add(_snap(vero, 5 + minuti / 1440, "1000"))
        await s.commit()
    async with env.sm() as s:
        g = await guasti(s, [vero], {vero: "Conto Vero"}, INIZIO, fine)
    assert {r["motivo"]: r["n"] for r in g["rifiuti"]} == {
        MOTIVI["TRADING_HALTED"]: 2, MOTIVI["STALE_QUOTE"]: 1, "motivo non indicato": 1}
    assert g["rifiuti_totale"] == 4 and g["veti"] == 2
    assert sorted(f["testo"] for f in g["fermi"]) == ["acceso", "broker giù"]
    assert [b["minuti"] for b in g["buchi"]] == [130]


async def _pronto(c, n):
    for _ in range(200):
        d = (await c.get("/api/resoconti-mensili")).json()
        if not d["in_corso"] and len(d["items"]) == n:
            return d
        await asyncio.sleep(0.05)
    raise AssertionError(d)


async def test_the_page_prepares_lists_and_downloads(env):
    await _conti(env)
    await _telegram(env)
    admin, _ = await env.add_user("admin")
    viewer, _ = await env.add_user("viewer")
    c, v = await env.client(admin), await env.client(viewer)
    vuoto = (await v.get("/api/resoconti-mensili")).json()
    assert (vuoto["items"], vuoto["interruttore"], vuoto["modello"], vuoto["stato"]) == ([], False, None, {})
    assert (await v.post("/api/resoconti-mensili/genera", json={"mese": "corrente"})).status_code == 403
    assert (await c.post("/api/resoconti-mensili/genera", json={"mese": "altro"})).status_code in (400, 422)

    r = await c.post("/api/resoconti-mensili/genera", json={"mese": "corrente"})
    assert r.status_code == 202 and r.json() == {"avviato": f"{OGGI:%Y-%m}"}
    assert (await c.post("/api/resoconti-mensili/genera", json={"mese": "scorso"})).status_code == 409
    await _pronto(c, 1)
    await c.post("/api/resoconti-mensili/genera", json={"mese": "scorso"})
    d = await _pronto(v, 2)
    assert [(i["mese"], i["parziale"], i["origine"]) for i in d["items"]] == [
        (f"{OGGI:%Y-%m}", True, "richiesta"), (M.chiave, False, "richiesta")]
    assert D(d["items"][1]["sintesi"]["risultato_eur"]) == D("42.37") and "pdf" not in d["items"][1]
    f = await v.get(f"/api/resoconti-mensili/{d['items'][0]['id']}/pdf")
    assert f.headers["content-type"] == "application/pdf" and "-parziale.pdf" in f.headers["content-disposition"]
    assert "PARZIALE" in _text(f.content)
    assert (await v.get("/api/resoconti-mensili/999/pdf")).status_code == 404
    # again: replaced, never doubled; no message for a report on demand
    await c.post("/api/resoconti-mensili/genera", json={"mese": "scorso"})
    await _pronto(c, 2)
    assert await _outbox(env.sm) == []
    async with env.sm() as s:
        n = await s.scalar(select(func.count()).select_from(McpAuditLog).where(
            McpAuditLog.method == "admin:resoconto_mensile"))
    assert n == 3 and ROUTE_ACTIONS[("POST", "/api/resoconti-mensili/genera")] == "system.monthly_report"


async def test_a_preparation_cut_by_a_restart_is_told(env):
    admin, _ = await env.add_user("admin")
    c = await env.client(admin)
    async with env.sm() as s:  # written before starting, and no process is doing it
        await servizio.save_stato(s, "in_corso", datetime.now(UTC), mese=M.chiave)
        await s.commit()
    d = (await c.get("/api/resoconti-mensili")).json()
    assert d["in_corso"] is None and d["stato"]["esito"] == "errore" and "interrotta" in d["stato"]["errore"]


async def test_nothing_is_prepared_if_the_audit_cannot_be_written(env, monkeypatch):
    from smtrading.admin import routes_resoconti as routes

    await _conti(env)
    admin, _ = await env.add_user("admin")
    c = await env.client(admin)
    vera = routes.write_audit

    async def rotto(*a, **k):
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "audit rotto")

    monkeypatch.setattr(routes, "write_audit", rotto)
    assert (await c.post("/api/resoconti-mensili/genera", json={"mese": "scorso"})).status_code >= 400
    assert (await c.get("/api/resoconti-mensili")).json()["in_corso"] is None
    monkeypatch.setattr(routes, "write_audit", vera)
    assert (await c.post("/api/resoconti-mensili/genera", json={"mese": "scorso"})).status_code == 202
    await _pronto(c, 1)


async def test_the_closed_month_takes_the_place_of_its_partial(env):
    await _conti(env)
    parziale = mese("corrente", M.fine)
    for m in (parziale, M):
        p = await _prepara(env, m)
        async with env.sm() as s, s.begin():
            await servizio.salva(s, p, "programma")
    async with env.sm() as s:
        assert [(r.mese, r.parziale) for r in await s.scalars(select(ResocontoMensile))] == [(M.inizio, False)]


async def test_migration_0093_up_and_down(fresh_db):
    from test_migrations import _alembic

    async def colonne() -> set[str]:
        engine = make_engine(fresh_db)
        async with engine.connect() as conn:
            got = set(await conn.scalars(text("select column_name from information_schema.columns "
                                              "where table_name = 'resoconti_mensili'")))
        await engine.dispose()
        return got

    assert await colonne() == {c.name for c in ResocontoMensile.__table__.columns}
    await asyncio.to_thread(_alembic, fresh_db, "downgrade", "0092")
    assert await colonne() == set()
    await asyncio.to_thread(_alembic, fresh_db, "upgrade", "head")
    assert await colonne()


async def test_the_chart_does_not_count_a_deposit_as_a_gain(env):
    """500 € put in on day 10: the line stays on the real result, and ends on the one printed above it."""
    await _conti(env, punti=False)
    await _versa(env, "500", "EUR")
    async with env.sm() as s:
        pid = await s.scalar(text("select id from portfolios where name = 'Conto Vero'"))
        s.add_all([_snap(pid, 0.5, "1000"), _snap(pid, 5, "1010"), _snap(pid, 10, "1510"), _snap(pid, 20, "1530")])
        await s.commit()
    t = (await _prepara(env)).dati["total"]
    per_giorno = {c["day"]: c for c in t["curve"]}
    prima, dopo = (per_giorno[M.inizio + timedelta(days=n)] for n in (7, 12))
    assert (prima["change_eur"], prima["return_pct"]) == (D(10), D(1))
    assert dopo["equity_eur"] == D(1510) and dopo["change_eur"] == D(10)
    assert (t["flows_eur"], t["change_eur"], t["return_pct"]) == (D(500), D(30), D(2))
    assert (t["curve"][-1]["change_eur"], t["curve"][-1]["return_pct"]) == (D(30), D(2))


async def test_the_indices_are_read_even_if_nothing_sampled_them(env):
    """No goal follows an index: `cover` writes the month's daily closes, also over an old sample, never twice."""
    from smtrading.goals.benchmark import BenchmarkSampler

    ore = [INIZIO + timedelta(days=n, hours=1) for n in range(-5, 28)]
    env.qs.set_bars("SPY", [Bar(t, D(1), D(1), D(1), D(100 + i), D(1)) for i, t in enumerate(ore)])
    async with env.sm() as s:
        s.add(Instrument(symbol="SPY", name="SPY", asset_class="us_equity", market="US", currency="EUR"))
        s.add(BenchmarkSnapshot(symbol="SPY", ts=INIZIO - timedelta(days=3, hours=2), price=D(102), currency="EUR",
                                fx_eur=D(1), price_eur=D(102)))
        await s.commit()
    for _ in range(2):
        await BenchmarkSampler(env.sm, env.qs, ROME).cover(["SPY", "QQQ"], M.inizio, datetime.now(UTC))
    async with env.sm() as s:
        n = await s.scalar(select(func.count()).select_from(BenchmarkSnapshot).where(BenchmarkSnapshot.symbol == "SPY"))
    assert n == len(ore) + 1
