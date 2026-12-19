"""Admin API of the page «Elaborazioni GPU» (owner's request of 08/12): the jobs that run on the GPU of the home PC,
today the local model's news reading (`smtrading.newsllm`). Reads for every portal user (viewer included), the
switches admin only; portal only, never MCP. Nothing here calls the PC: the model's status is what the worker job
last saw.

    GET /api/elaborazioni-gpu
        {interruttori: {modello, classificazione, sentinella, recupero, podcast, podcast_ita, podcast_usa (the podcast's: on by default),
                        ripasso (off by default), umore, umore_avviso («umore dei social», off by default),
                        riassunti, documenti, documenti_ue, documenti_pdf, prima_dei_conti, prima_dei_conti_telegram, conference_call
                        (usi 4, 6, 7, 8, off)},
         modelli: {scelti: {classificazione, podcast, fonti_eu, umore, riassunti, documenti, prima_dei_conti,
                   conference_call (None: no model, the job does nothing)}, disponibili: [{nome, etichetta}],
                   per_lavoro: {visione: [{nome, etichetta}]} (the jobs with a list of their own),
                   predefinito, opzionali},
         umore: {fermo (why it does nothing, null when it works), ultimo_giro, ultima_lettura, ultimo_errore},
         documenti: {schede, schede_oggi, ultimo_giro, esito} (uso 6, `documenti.schede.stato`),
         prima_dei_conti: {esito, at, …} (the job's last status, `primadeiconti.job`; {} before its first pass),
         informazioni: {banche_centrali, dati_macro, internal_dealing, legami, voci: {at, esito, …}} (the last pass of
                       each part, `informazioni.job`; {} before the first),
         modello: {indirizzo, nome, versione, raggiungibile, caricato, controllato_at, ultima_risposta,
                   irraggiungibile_da, ultimo_errore},
         classificazione: {ultimo_giro, in_coda, oggi, errori_oggi, gravi_oggi, secondi_per_notizia, ogni_minuti,
                           massimo_per_giro},
         sentinella: {cieca: attiva | ferma | spenta, da, avvisi_oggi, ultime_gravi: [notizia]},
         recupero: {fatte, da_fare, finestra, per_minuto, ultima_notte},
         ripasso: {da_fare (past news read by an older version, not yet by the current one), rilette (past news the
                   current version read again), finestra, ultima_notte}}
        «oggi»: since midnight in Rome, current version only, the rounds' news (not the night's backfill).
        notizia: {id, …, riassunto, titoli, versione, fatto_id, n_fonti, avviso: inviato | in_riepilogo | riepilogato
                  | null, avviso_per: portafoglio | osservazione | indiretto | null (the sentinel's case: a title held
                  on a real-money account, in watch there, or held and hit by a news item on another company)}
    GET /api/elaborazioni-gpu/adesso
        the panel «Adesso»: the work running now, the next one, the model, tonight's backfill (`gpu_adesso`)
    GET /api/elaborazioni-gpu/umore
        the Plancia's «Umore dei social» (owner 12/12), Bluesky only, never Reddit (`umore.plancia.riepilogo`):
        {fonte, acceso, fermo (why the job does nothing, null when it works), ultimo_giro_at, ultima_lettura_at,
         oggi: {raccolti, letti}, titoli: [{simbolo, in_portafoglio, avviso, menzioni, tono_medio (-2..+2),
         media_30g, rapporto, storico, segnali}]}
    GET /api/elaborazioni-gpu/notizie?tipo&direzione&grave&simbolo&importanza&q&limit&prima_di
        {items: [notizia], prossimo: id | null}: the current readings (the latest `ok` row of each news item, whatever
        its version), newest published first; `simbolo` matches the principale or any title involved
    PUT /api/elaborazioni-gpu/interruttori {modello?, classificazione?, sentinella?, recupero?, podcast?, podcast_ita?,
        podcast_usa?, podcast_voce_b?, ripasso?, umore?, umore_avviso?, riassunti?, documenti?, documenti_ue?, documenti_pdf?,
        prima_dei_conti?, prima_dei_conti_telegram?, conference_call?, notizie_sera?, banche_centrali?, dati_macro?,
        internal_dealing?, legami?, voci?, protezione_testi?, traduzione_notizie?,
        resoconto_mensile?} -> as GET;
        `modello` is the `local_llm` connector's `enabled`; audited («admin:elaborazioni_gpu»)
    GET /api/elaborazioni-gpu/riassunti
        the digests for the agents (uso 4, `newsllm.riassunti`): {interruttore, modello (null: none chosen, the job
        does nothing), stato (the job's state), serviti: [the last 7 days in Rome: chiamate, riassunti,
        caratteri_prima, caratteri_dopo, risparmio_pct]}
    PUT /api/elaborazioni-gpu/modelli {classificazione?, podcast?, fonti_eu?, umore?, riassunti?, documenti?,
        prima_dei_conti?, conference_call?, banche_centrali?, dati_macro?, legami?, voci?,
        resoconto_mensile?, visione?} -> as GET (a job of `settings.UNSET_JOBS`: "" or null = no model, the job does nothing)
        audited («admin:elaborazioni_gpu_modelli»). A new model of the classification is a new version: the lab sees
        the news read by that model only, the archive is read again at night (`recupero`).
"""

from datetime import UTC, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, StrictBool
from redis.exceptions import RedisError
from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from smtrading.admin.auth import CurrentUser, DbSession, RedisClient, require_access, require_admin
from smtrading.admin.common import _invalid
from smtrading.admin.gpu_adesso import adesso_dto
from smtrading.agents.service import write_audit
from smtrading.documenti.schede import stato as documenti_stato
from smtrading.informazioni import job as informazioni_job
from smtrading.newsllm import classify, client, job, riassunti, settings
from smtrading.newsllm.agenti import current
from smtrading.newsllm.alerts import alerts_today
from smtrading.newsllm.models import NewsClassification, NewsFact, NewsFactMember
from smtrading.newsllm.prompt import DIREZIONI, TIPI
from smtrading.primadeiconti import job as primadeiconti_job
from smtrading.storico.dati_models import NewsRow
from smtrading.umore import job as umore_job
from smtrading.umore import plancia as umore_plancia

router = APIRouter(prefix="/api/elaborazioni-gpu", tags=["gpu"], dependencies=[Depends(require_access)])

ROME = ZoneInfo("Europe/Rome")
LATEST_GRAVE = 10
MAX_LIMIT = 200


class SwitchesIn(BaseModel):
    modello: StrictBool | None = None
    classificazione: StrictBool | None = None
    sentinella: StrictBool | None = None
    recupero: StrictBool | None = None
    podcast: StrictBool | None = None
    podcast_ita: StrictBool | None = None
    podcast_usa: StrictBool | None = None
    podcast_voce_b: StrictBool | None = None  # E16: the voice B (VoxCPM2 via SMMesh only), off by default
    ripasso: StrictBool | None = None
    umore: StrictBool | None = None
    umore_avviso: StrictBool | None = None
    riassunti: StrictBool | None = None
    documenti: StrictBool | None = None
    documenti_ue: StrictBool | None = None
    documenti_pdf: StrictBool | None = None  # E22: the PDFs of the press releases, pictures included
    prima_dei_conti: StrictBool | None = None
    prima_dei_conti_telegram: StrictBool | None = None
    conference_call: StrictBool | None = None
    notizie_sera: StrictBool | None = None  # E10: the evening grave news on titles not ours (on by default)
    protezione_testi: StrictBool | None = None  # texts with hidden instructions withheld from the agents (on)
    traduzione_notizie: StrictBool | None = None  # the headlines in Italian (newsllm.traduzioni), off by default
    resoconto_mensile: StrictBool | None = None  # the monthly PDF report (smtrading.resoconto), off by default
    # the five pieces of information of 16/12 (smtrading.informazioni), off by default
    banche_centrali: StrictBool | None = None
    dati_macro: StrictBool | None = None
    internal_dealing: StrictBool | None = None
    legami: StrictBool | None = None
    voci: StrictBool | None = None


class ModelsIn(BaseModel):
    classificazione: str | None = None
    podcast: str | None = None
    fonti_eu: str | None = None  # optional job: "" or null = no model (smtrading.fontieu)
    umore: str | None = None  # optional job: "" or null = no model (smtrading.umore)
    riassunti: str | None = None  # null: back to «nessuno» (the job does nothing)
    documenti: str | None = None  # optional job: "" or null = no model (smtrading.documenti)
    prima_dei_conti: str | None = None  # optional job: "" or null = no model (smtrading.primadeiconti)
    conference_call: str | None = None  # optional job: "" or null = no model (smtrading.conferencecall)
    # optional jobs of smtrading.informazioni (16/12): "" or null = no model
    banche_centrali: str | None = None
    dati_macro: str | None = None
    legami: str | None = None
    voci: str | None = None
    traduzione_notizie: str | None = None  # optional job: "" or null = no model (newsllm.traduzioni)
    resoconto_mensile: str | None = None  # optional job: it only picks ready sentences; no model = the fixed ones
    visione: str | None = None  # optional job, one of client.VISIONE: "" or null = no model (documenti.visione)


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


def _item(c: NewsClassification, n: NewsRow, fatto: tuple[int | None, int | None] = (None, None)) -> dict[str, Any]:
    return {"id": c.id, "news_id": n.id, "titolo": n.title, "link": n.link, "fonte": n.source,
            "pubblicata": _iso(n.published_at), "simbolo": c.simbolo, "simbolo_modello": c.simbolo_modello,
            "etichette": list(n.symbols or []), "tipo": c.tipo, "direzione": c.direzione,
            "importanza": c.importanza, "grave_modello": c.grave_modello, "grave_regola": c.grave_regola,
            "motivo": c.motivo, "riassunto": c.riassunto, "titoli": c.titoli or [], "versione": c.version,
            "fatto_id": fatto[0], "n_fonti": fatto[1], "avviso": c.avviso, "avviso_per": c.avviso_per,
            "classificata": _iso(c.classified_at)}


def _with_fact(q):
    return (q.add_columns(NewsFact.id, NewsFact.n_fonti)
            .outerjoin(NewsFactMember, NewsFactMember.news_id == NewsClassification.news_id)
            .outerjoin(NewsFact, NewsFact.id == NewsFactMember.fatto_id))


def _grave():
    return or_(NewsClassification.grave_modello.is_(True), NewsClassification.grave_regola.is_(True))


async def _count(session: AsyncSession, *where) -> int:
    return int(await session.scalar(select(func.count()).select_from(NewsClassification).where(*where)) or 0)


async def _dto(session: AsyncSession) -> dict[str, Any]:
    now = datetime.now(UTC)
    midnight = datetime.combine(now.astimezone(ROME).date(), time(0), tzinfo=ROME).astimezone(UTC)
    sw = await settings.load_switches(session)
    st = await settings.load_state(session)
    base_url, default_model, _ = await settings.model_config(session)
    models = await settings.load_models(session)
    model = models["classificazione"] or default_model
    umore = await umore_job.load_state(session)
    version = settings.version_of(model)
    probe = st.get("modello") if isinstance(st.get("modello"), dict) else {}
    cur = NewsClassification.version == version
    older = aliased(NewsClassification)  # a reading of another version: the news item was read again
    # the day's rounds: news seen in the rounds' window (the night's backfill has its own counts)
    today = and_(NewsClassification.classified_at >= midnight,
                 NewsClassification.news_id.in_(select(NewsRow.id).where(NewsRow.first_seen_at >= now - classify.RECENT)))
    grave_rows = (await session.execute(_with_fact(
        select(NewsClassification, NewsRow).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(*current(), _grave(), NewsClassification.simbolo.is_not(None))
        .order_by(NewsRow.published_at.desc(), NewsClassification.id.desc()).limit(LATEST_GRAVE)))).all()
    since = st.get("unreachable_since")
    blind = ("spenta" if not (sw["modello"] and sw["classificazione"])
             else "ferma" if since else "attiva")
    giro = st.get("ultimo_giro") if isinstance(st.get("ultimo_giro"), dict) else None
    secs = (await session.scalar(select(func.avg(NewsClassification.seconds)).where(cur, today)))
    return {
        "interruttori": sw,
        "documenti": await documenti_stato(session),
        "modelli": {"scelti": models, "predefinito": default_model, "opzionali": sorted(settings.UNSET_JOBS),
                    "disponibili": [{"nome": n, "etichetta": e} for n, e in client.MODELS.items()],
                    "per_lavoro": {j: [{"nome": n, "etichetta": e} for n, e in settings.modelli_per(j).items()]
                                   for j in sorted(settings.VISION_JOBS)}},
        "modello": {"indirizzo": base_url, "nome": model, "versione": version,
                    "raggiungibile": probe.get("raggiungibile"), "caricato": probe.get("caricato"),
                    "controllato_at": probe.get("controllato_at"), "ultima_risposta": st.get("ultima_risposta"),
                    "irraggiungibile_da": since, "ultimo_errore": st.get("ultimo_errore")},
        "classificazione": {
            "ultimo_giro": giro, "in_coda": await classify.queue_length(session, version, now),
            "oggi": await _count(session, cur, today, NewsClassification.esito == "ok"),
            "errori_oggi": await _count(session, cur, today, NewsClassification.esito == "errore"),
            "gravi_oggi": await _count(session, cur, today, NewsClassification.esito == "ok", _grave()),
            "secondi_per_notizia": round(float(secs), 2) if secs is not None else None,
            "ogni_minuti": job.ROUND_S // 60, "massimo_per_giro": job.ROUND_MAX},
        "sentinella": {"cieca": blind, "da": since if blind == "ferma" else None,
                       "avvisi_oggi": await alerts_today(session, midnight),
                       "ultime_gravi": [_item(c, n, (f, k)) for c, n, f, k in grave_rows]},
        "recupero": {
            "fatte": int(await session.scalar(
                select(func.count()).select_from(NewsClassification)
                .join(NewsRow, NewsRow.id == NewsClassification.news_id)
                .where(cur, NewsRow.first_seen_at < now - classify.RECENT)) or 0),
            "da_fare": await classify.backlog_length(session, version, now),
            "finestra": f"{job.BACKFILL_FROM:%H:%M}–{job.BACKFILL_TO:%H:%M}",
            "per_minuto": job.BACKFILL_BATCH,
            "ultima_notte": st.get("recupero") if isinstance(st.get("recupero"), dict) else None},
        "ripasso": {
            "da_fare": await classify.ripasso_length(session, version, now),
            "rilette": int(await session.scalar(
                select(func.count()).select_from(NewsClassification)
                .join(NewsRow, NewsRow.id == NewsClassification.news_id)
                .where(cur, NewsRow.first_seen_at < now - classify.RECENT,
                       select(older.id).where(older.news_id == NewsRow.id, older.version != version,
                                              older.esito == "ok").exists())) or 0),
            "finestra": f"{job.BACKFILL_FROM:%H:%M}–{job.BACKFILL_TO:%H:%M}",
            "ultima_notte": st.get("ripasso") if isinstance(st.get("ripasso"), dict) else None},
        "umore": {"fermo": umore.get("fermo", "spento"), "ultimo_giro": umore.get("ultimo_giro"),
                  "ultima_lettura": umore.get("ultima_lettura"), "ultimo_errore": umore.get("ultimo_errore")},
        "prima_dei_conti": await primadeiconti_job.load_stato(session),
        "informazioni": await informazioni_job.load_state(session),
    }


@router.get("")
async def get_gpu(session: DbSession) -> dict:
    return await _dto(session)


@router.get("/adesso")
async def get_now(session: DbSession, redis: RedisClient) -> dict:
    return await adesso_dto(session, redis, datetime.now(UTC))


@router.get("/umore")
async def get_social_mood(session: DbSession) -> dict:
    state = await umore_job.load_state(session)
    giro = state.get("ultimo_giro") if isinstance(state.get("ultimo_giro"), dict) else {}
    lettura = state.get("ultima_lettura") if isinstance(state.get("ultima_lettura"), dict) else {}
    return {**await umore_plancia.riepilogo(session, datetime.now(UTC)), "fermo": state.get("fermo", "spento"),
            "ultimo_giro_at": giro.get("at"), "ultima_lettura_at": lettura.get("at")}


@router.get("/notizie")
async def get_news(session: DbSession, tipo: str | None = None, direzione: str | None = None,
                   grave: bool | None = None, simbolo: str | None = None,
                   importanza: int | None = Query(None, ge=1, le=3), q: str | None = Query(None, max_length=100),
                   limit: int = Query(50, ge=1, le=MAX_LIMIT), prima_di: int | None = None) -> dict:
    if tipo is not None and tipo not in TIPI:
        raise _invalid("tipo", "tipo sconosciuto")
    if direzione is not None and direzione not in DIREZIONI:
        raise _invalid("direzione", "direzione sconosciuta")
    where = list(current())
    if tipo:
        where.append(NewsClassification.tipo == tipo)
    if direzione:
        where.append(NewsClassification.direzione == direzione)
    if grave is not None:
        where.append(_grave() if grave else ~_grave())
    if simbolo and simbolo.strip():
        sym = simbolo.strip().upper()
        where.append(or_(NewsClassification.simbolo == sym, NewsClassification.simboli.contains([sym])))
    if importanza is not None:
        where.append(NewsClassification.importanza == importanza)
    if q and q.strip():  # words of the headline, in order, case ignored
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append(NewsRow.title.ilike(like, escape="\\"))
    if prima_di is not None:  # the page after the item `prima_di`, in the same order
        at = await session.scalar(select(NewsRow.published_at).join(
            NewsClassification, NewsClassification.news_id == NewsRow.id).where(NewsClassification.id == prima_di))
        if at is not None:
            where.append(tuple_(NewsRow.published_at, NewsClassification.id) < tuple_(at, prima_di))
    rows = (await session.execute(_with_fact(
        select(NewsClassification, NewsRow).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(*where).order_by(NewsRow.published_at.desc(), NewsClassification.id.desc())
        .limit(limit + 1)))).all()
    items = [_item(c, n, (f, k)) for c, n, f, k in rows[:limit]]
    return {"items": items, "prossimo": items[-1]["id"] if len(rows) > limit else None}


@router.get("/riassunti")
async def get_digests(session: DbSession, redis: RedisClient) -> dict:
    sw = await settings.load_switches(session)
    try:
        serviti = await riassunti.served(redis, datetime.now(UTC))
    except (RedisError, OSError):  # a Redis that does not answer costs the counts only
        serviti = []
    return {"interruttore": sw["riassunti"], "modello": await settings.job_model(session, riassunti.JOB),
            "stato": await riassunti.load_state(session), "serviti": serviti}


@router.put("/interruttori", dependencies=[Depends(require_admin)])
async def put_switches(body: SwitchesIn, user: CurrentUser, session: DbSession) -> dict:
    changes = {k: v for k, v in body.model_dump().items() if k in body.model_fields_set and v is not None}
    if not changes:
        raise _invalid("interruttori", "indica almeno un interruttore")
    await settings.save_switches(session, changes)
    await write_audit(session, agent_id=None, method="admin:elaborazioni_gpu", params={"by": user.email, **changes},
                      outcome="ok", latency_ms=0)
    await session.commit()
    return await _dto(session)


@router.put("/modelli", dependencies=[Depends(require_admin)])
async def put_models(body: ModelsIn, user: CurrentUser, session: DbSession) -> dict:
    changes = {k: v for k, v in body.model_dump().items()
               if k in body.model_fields_set and (v is not None or k in settings.UNSET_JOBS)}
    if not changes:
        raise _invalid("modelli", "indica il modello di almeno un lavoro")
    for k, v in changes.items():
        if v in ("", None) and k in settings.UNSET_JOBS:
            changes[k] = None  # back to «nessun modello»: the job does nothing
        elif v not in settings.modelli_per(k):
            raise _invalid(k, f"modello sconosciuto: scegline uno fra {', '.join(settings.modelli_per(k))}")
    await settings.save_models(session, changes)
    await write_audit(session, agent_id=None, method="admin:elaborazioni_gpu_modelli",
                      params={"by": user.email, **changes}, outcome="ok", latency_ms=0)
    await session.commit()
    return await _dto(session)
