"""«Lavori notturni»: every portal user reads the night jobs (`GET /api/lavori-notturni`), each
judged on the evidence it already leaves (job_runs, its tables, app_settings, Redis, the
Paperclip reader's copy), and the night strategies with their limits as configured."""
# ruff: noqa: F811  (the fixtures of test_admin_lab, imported then requested)

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from general_view import link_real_money
from redis.asyncio import Redis
from sqlalchemy import select
from test_admin_lab import _login, _world, client, sm  # noqa: F401  (the fixtures)

from smtrading.autorules.tables import AutoRule, AutoRuleVersion
from smtrading.instruments.models import Instrument
from smtrading.lab.models import LabNight
from smtrading.neurograph.models import NeurographExportNight
from smtrading.nightjobs.plan import ROME
from smtrading.nightjobs.service import lavori_notturni
from smtrading.portfolios.models import PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import AppSetting, JobRun, TradingHalt
from smtrading.storico.models import StoricoSend
from smtrading.worker.jobstate import JOBS_KEY

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=ROME)  # Tuesday afternoon: the night of 7 → 8 is over


def rome(d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(2026, 12, d, hh, mm, tzinfo=ROME)


class _Settings:
    neurograph_export_key = "set"


async def _evidence(sm) -> dict:
    async with sm() as s:
        s.add_all([
            JobRun(job="interest", key="2026-12-07", ran_at=rome(8, 1, 0) + timedelta(seconds=19)),
            JobRun(job="twins.evaluate", key="t:NYSE:2026-12-07", ran_at=rome(7, 22, 33)),
            JobRun(job="twins.evaluate", key="t:XETRA:2026-12-07", ran_at=rome(7, 18, 3)),
            JobRun(job="lab.nightly", key="2026-12-07", ran_at=rome(7, 22, 42)),
            JobRun(job="neurograph barre1m v2", key="2017-03-22", ran_at=rome(8, 1, 2)),
            JobRun(job="neurograph barre1m v2", key="2017-03-23", ran_at=rome(8, 6, 50)),
            JobRun(job="telegram.digest", key="2026-12-08", ran_at=rome(8, 7, 0)),
            LabNight(ref="LAB-1", day=date(2026, 12, 7), status="ok", created_at=rome(7, 22, 41)),
            LabNight(ref="LAB-2", day=date(2026, 12, 7), status="errore", message="ZeroDivisionError",
                     created_at=rome(7, 22, 42)),
            NeurographExportNight(night=date(2026, 12, 8), outcome="outage", ran_at=rome(8, 0, 32)),
            StoricoSend(tipo="1d", giorno=date(2020, 1, 2), version=2, status="confirmed", rows=500,
                        sent_at=rome(8, 2, 0)),
            StoricoSend(tipo="1m", giorno=date(2026, 5, 8), version=1, status="confirmed",
                        rows=1_000_000, sent_at=rome(8, 3, 0)),
            StoricoSend(tipo="prezzi", giorno=date(2026, 12, 7), version=1, status="rejected", rows=0,
                        sent_at=rome(8, 3, 1)),
            AppSetting(key="neurograph_storico", value={"on": True, "tipi": ["1d", "1m", "prezzi"]}),
            AppSetting(key="backup.state", value={"history": [
                {"kind": "backup", "status": "ok", "error": None, "duration_s": 23.5,
                 "size_bytes": 28 * 1024 * 1024, "started_at": rome(8, 3, 30).isoformat()}]}),
            AppSetting(key="lab_usage_guard_state", value={
                "state": "pausa", "reason": "settimana 75% >= 70%",
                "checked_at": (NOW - timedelta(minutes=5)).isoformat(),
                "fetched_at": (NOW - timedelta(minutes=4)).isoformat()}),
            AppSetting(key="paperclip_cycles", value={
                "read_at": NOW.isoformat(), "error": None,
                "routines": [
                    {"id": "r-lab", "title": "Sera del Laboratorio (23:10)", "status": "active",
                     "agent_id": "a1", "triggers": [{"cron": "10 23 * * *", "tz": "Europe/Rome",
                                                     "enabled": False}]},
                    {"id": "r-usa", "title": "Chiusura USA (serale)", "status": "active", "agent_id": "a2",
                     "triggers": [{"cron": "15 22 * * 1-5", "tz": "Europe/Rome", "enabled": True}]},
                    {"id": "r-risk", "title": "Sentinella rischio (oraria)", "status": "active",
                     "agent_id": "a2", "triggers": [{"cron": "0 9,22 * * 1-5", "tz": "Europe/Rome",
                                                     "enabled": True}]},
                    {"id": "r-day", "title": "Ciclo del mattino (09:05)", "status": "active",
                     "agent_id": "a2", "triggers": [{"cron": "5 9 * * 1-5", "tz": "Europe/Rome",
                                                     "enabled": True}]},
                ],
                "executions": [
                    {"routine_id": "r-risk", "status": "done", "created_at": rome(7, 22, 0).isoformat(),
                     "closed_at": rome(7, 22, 1).isoformat()},
                ]}),
            AppSetting(key="paperclip_models", value={"agents": {"a2": {"name": "Portfolio Manager"}}}),
        ])
        await s.commit()
    return {}


async def _redis(redis_url) -> Redis:
    r = Redis.from_url(redis_url)
    await r.delete(JOBS_KEY, "storico:lavoro", "storico:dati:lavoro")
    await r.set("storico:lavoro", json.dumps({"aggiornamento_serale": "2026-12-07",
                                              "at": rome(8, 7, 26).isoformat(), "recupero": True,
                                              "passata": {"calls": 14, "bars": 2000, "errors": 0}}))
    await r.hset(JOBS_KEY, mapping={
        "system sentinel": json.dumps({"state": "running", "crashes": 1,
                                       "last_crash_at": rome(8, 2).timestamp(),
                                       "last_error": "RuntimeError: boom",
                                       "last_tick_at": NOW.timestamp()}),
        "order processor": json.dumps({"state": "running", "crashes": 0, "last_crash_at": None}),
    })
    return r


async def test_the_last_night_from_the_evidence(sm, redis_url):
    await _evidence(sm)
    redis = await _redis(redis_url)
    try:
        async with sm() as s:
            out = await lavori_notturni(s, redis, NOW.astimezone(UTC), _Settings())
    finally:
        await redis.delete(JOBS_KEY, "storico:lavoro")
        await redis.aclose()
    assert out["notte"]["inizio"] == rome(7, 22) and out["notte"]["in_corso"] is False
    jobs = {r["id"]: r for r in out["lavori"]}

    assert jobs["interessi"]["esito"] == "ok" and jobs["interessi"]["durata_s"] == 19
    # 15/12: the «twins.evaluate» rows are the Ricerca's and the Laboratorio's trials (the twins were retired on
    # 09/12): the row says so; the twins' evening recap row is gone (it was «saltato» every US evening)
    usa = jobs["gemelli_usa"]
    assert usa["esito"] == "ok" and usa["nome"] == "Prove di Ricerca e Laboratorio: valutazione USA"
    assert usa["quantita"] == "1 valutazioni (portafoglio di prova × borsa)"  # Europe's left out
    assert "gemelli_riepilogo" not in jobs
    assert not [r for r in out["lavori"] if "emell" in r["nome"] + r["cosa"]]
    lab = jobs["lab_segnali"]
    assert lab["esito"] == "errore" and "1 codice in errore" in lab["motivo"]
    assert lab["durata_s"] == 60  # first night written 22:41 → claimed 22:42
    assert jobs["invio_sestante"]["esito"] == "errore"
    assert jobs["invio_sestante"]["motivo"] == "Sestante non raggiungibile"
    st = jobs["storico_sestante"]
    assert st["esito"] == "errore" and st["motivo"] == "1 giorno rifiutato"
    assert st["quantita"].startswith("inviati 2 giorni a Sestante (di cui 1 reinviati): 1d 1 · 1m 1")
    assert jobs["barre1m_sestante"]["quantita"] == "inviati 2 giorni"
    assert jobs["backup"]["esito"] == "ok" and jobs["backup"]["quantita"] == "28 MB"
    assert jobs["backup"]["durata_s"] == 23
    assert jobs["azioni_societarie"]["esito"] == "saltato"  # no job_runs «corporate»
    assert jobs["riepilogo_notte"]["esito"] == "ok"
    assert jobs["storico_serale"]["esito"] == "ok"
    assert jobs["storico_recupero"]["esito"] == "ok"
    assert jobs["prova_ripristino"]["esito"] == "non_previsto"  # Sundays only
    assert jobs["prova_ripristino"]["prossimo_avvio"] == rome(13, 4)
    assert jobs["lab_istantanea"]["esito"] == "non_previsto"  # not in this worker
    assert jobs["sentinella_sistema"]["esito"] == "errore"
    assert "02:00" in jobs["sentinella_sistema"]["motivo"]
    assert jobs["ordini_stop"]["esito"] == "ok"
    assert jobs["regole_automatiche"]["esito"] == "errore"  # no «scalper» in worker:jobs
    assert jobs["pc_guardia"]["esito"] == "ok" and "pausa" in jobs["pc_guardia"]["quantita"]
    assert jobs["pc_controllo"]["esito"] == "nessuna_traccia"

    agents = {r["nome"]: r for r in out["lavori"] if r["chi"] == "agente"}
    assert "Ciclo del mattino (09:05)" not in agents  # a day cycle
    sera = agents["Sera del Laboratorio (23:10)"]
    assert sera["esito"] == "saltato" and "guardia del consumo" in sera["motivo"]
    assert sera["orario"] == "ogni giorno 23:10 (trigger spento)"
    usa = agents["Chiusura USA (serale)"]
    assert usa["esito"] == "saltato" and usa["orario"] == "lun-ven 22:15"
    assert usa["agente"] == "Portfolio Manager" and usa["prossimo_avvio"] == rome(8, 22, 15)
    risk = agents["Sentinella rischio (oraria)"]
    assert risk["esito"] == "ok" and risk["durata_s"] == 60 and risk["orario"] == "lun-ven 22:00"

    # the scheduled jobs come in order of their start, the always-on ones last
    order = [r["id"] for r in out["lavori"]]
    assert order.index("lab_segnali") < order.index("backup") < order.index("sentinella_sistema")
    assert out["paperclip"]["errore"] is None


async def test_the_night_strategies_with_their_limits(sm, redis_url):
    async with sm() as s:
        original = await create_portfolio(s, name="Portafoglio Alpaca", initial_cash=Decimal(10000))
        twin = await create_portfolio(s, name="Gemello · Portafoglio Alpaca", initial_cash=Decimal(10000))
        twin.twin_of_id = original.id
        twin.in_totals = False
        auto = await create_portfolio(s, name="Regole", initial_cash=Decimal(5000))
        auto.auto_rules_enabled = True
        auto.auto_brakes = {"max_loss_day_pct": "3", "max_consecutive_losses": None}
        symbol = await s.scalar(select(Instrument.symbol).order_by(Instrument.symbol).limit(1))
        rule = AutoRule(id=uuid.uuid4(), portfolio_id=auto.id, symbol=symbol, model="breakout",
                        status="active", version=1)
        s.add(rule)
        await s.flush()
        s.add(AutoRuleVersion(rule_id=rule.id, version=1, params={}, notional=Decimal(200),
                              brakes={"max_consecutive_losses": 2}, created_by="admin"))
        s.add(TradingHalt(scope="portfolio", portfolio_id=original.id, reason="prova del blocco",
                          set_by="admin@example.com"))
        await link_real_money(s, original.id, auto.id)
        lab = await create_portfolio(s, name="Laboratorio", initial_cash=Decimal(20000))
        lab.lab = True
        # owner 09/12: a hidden test portfolio (simulated, out of the totals, no link, not
        # the Laboratorio, not a twin) has no night work and is listed nowhere on the page
        hidden = await create_portfolio(s, name="Opzioni prova", initial_cash=Decimal(1000))
        hidden.in_totals = False
        s.add(TradingHalt(scope="portfolio", portfolio_id=hidden.id, reason="blocco nascosto",
                          set_by="admin@example.com"))
        hidden.status = PortfolioStatus.reduce_only
        hidden.reduce_only_reason = "prova"
        await s.commit()
    redis = Redis.from_url(redis_url)
    try:
        async with sm() as s:
            out = await lavori_notturni(s, redis, NOW.astimezone(UTC), _Settings())
    finally:
        await redis.aclose()
    st = out["strategie"]
    assert st["globali"]["kill_switch"] is False
    assert st["globali"]["silenzio_telegram"] == "23:00–07:00"
    assert st["globali"]["blocchi_portafoglio"][0]["portafoglio"] == "Portafoglio Alpaca"
    groups = {g["tipo"]: g for g in st["gruppi"]}
    assert set(groups) == {"laboratorio", "gemelli", "regole_automatiche", "agenti"}
    assert groups["laboratorio"]["vuoto"] == "Nessuna strategia del Laboratorio attiva"
    assert any("5 strategie sperimentali" in r for r in groups["laboratorio"]["regole"])
    assert any("70%" in r for r in groups["laboratorio"]["regole"])  # the guard's threshold
    tw = groups["gemelli"]["portafogli"]
    assert [p["nome"] for p in tw] == ["Gemello · Portafoglio Alpaca"]
    assert tw[0]["originale"] == "Portafoglio Alpaca" and tw[0]["conto"] == "simulato"
    limits = {x["nome"]: x["valore"] for x in tw[0]["limiti"]}
    assert "Perdita giornaliera massima" in limits and limits["Leva"] == "1"
    rules = groups["regole_automatiche"]
    assert rules["voci"][0]["nome"] == f"{symbol} · rottura"
    assert rules["voci"][0]["stato"] == "attiva"
    assert {x["nome"]: x["valore"] for x in rules["voci"][0]["limiti"]}["Perdite di fila"] == "2"
    pf_brakes = {x["nome"]: x["valore"] for x in rules["portafogli"][0]["freni"]}
    assert pf_brakes == {"Perdita del giorno (%)": "3%"}
    agents = {p["nome"]: p for p in groups["agenti"]["portafogli"]}
    assert "blocco aperture: prova del blocco" in agents["Portafoglio Alpaca"]["stato"]
    assert "Gemello · Portafoglio Alpaca" not in agents
    assert [p["nome"] for p in groups["laboratorio"]["portafogli"]] == ["Laboratorio"]
    assert "Opzioni prova" not in json.dumps(st, default=str)
    assert [h["portafoglio"] for h in st["globali"]["blocchi_portafoglio"]] == ["Portafoglio Alpaca"]


async def test_every_portal_user_reads_it(sm, client):
    c, _ = client
    assert (await c.get("/api/lavori-notturni")).status_code == 401
    viewer = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    await _world(sm, viewer)
    await _login(c, viewer)
    r = await c.get("/api/lavori-notturni")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"ora", "notte", "lavori", "paperclip", "strategie"}
    ids = {row["id"] for row in body["lavori"]}
    assert {"backup", "invio_sestante", "lab_segnali", "pc_guardia"} <= ids
    row = next(x for x in body["lavori"] if x["id"] == "backup")
    assert set(row) >= {"nome", "chi", "orario", "cosa", "traccia", "previsto", "prossimo_avvio",
                        "esito", "motivo", "inizio", "fine", "durata_s", "quantita"}
    assert [g["tipo"] for g in body["strategie"]["gruppi"]] == [
        "laboratorio", "gemelli", "regole_automatiche", "agenti"]


async def _newsllm(sm, switches: dict | None, state: dict | None) -> dict:
    from smtrading.connectors.models import Connector
    async with sm() as s:
        if switches is not None:
            s.add(AppSetting(key="newsllm.switches", value=switches))
            conn = await s.get(Connector, "local_llm")
            conn.enabled = bool(switches.get("modello"))
        if state is not None:
            s.add(AppSetting(key="newsllm.state", value=state))
        await s.commit()
    return {}


async def _recupero(sm, redis_url, now) -> dict:
    redis = await _redis(redis_url)
    try:
        async with sm() as s:
            out = await lavori_notturni(s, redis, now, _Settings())
    finally:
        await redis.delete(JOBS_KEY, "storico:lavoro")
        await redis.aclose()
    return {r["id"]: r for r in out["lavori"]}["notizie_recupero"]


async def test_news_backfill_off_then_done(sm, redis_url):
    """«Notizie: recupero col modello locale» (00:30–06:30): off until switched on from «Elaborazioni GPU»; then
    judged on the job's state (newsllm.state.recupero of that night)."""
    job = await _recupero(sm, redis_url, NOW.astimezone(UTC))
    assert job["esito"] == "non_previsto" and job["motivo"] == "spento dalla pagina Elaborazioni GPU"
    await _newsllm(sm, {"modello": True, "classificazione": True, "sentinella": False, "recupero": True},
                   {"recupero": {"notte": "2026-12-08", "classificate": 600, "errori": 3,
                                 "ultimo_at": rome(8, 6, 29).isoformat(), "finito": False}})
    job = await _recupero(sm, redis_url, NOW.astimezone(UTC))
    assert job["esito"] == "ok" and job["quantita"] == "600 notizie classificate, 3 errori"


async def test_news_backfill_nothing_when_model_away(sm, redis_url):
    await _newsllm(sm, {"modello": True, "classificazione": True, "sentinella": False, "recupero": True},
                   {"unreachable_since": rome(7, 20).isoformat(),
                    "recupero": {"notte": "2026-12-07", "classificate": 15, "errori": 0, "finito": False}})
    job = await _recupero(sm, redis_url, NOW.astimezone(UTC))
    assert job["esito"] == "saltato" and job["motivo"] == "modello locale non raggiungibile"
