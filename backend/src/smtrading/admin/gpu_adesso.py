"""The panel «Adesso» of «Elaborazioni GPU» (owner 09/12): what the GPU is doing now and how tonight's backfill goes,
in one read for a poll every ~10 s. Reads the jobs' live records (`newsllm.adesso`, Redis), the state the worker last
wrote (`newsllm.state`) and the classified news. The one question to the PC: is the model working now (also for
requests that are not SMTrading's jobs, e.g. a test script), `LocalLlm.occupato`, which never makes llama-swap load
the model; cached BUSY_TTL_S in Redis so many open tabs ask once.

    {ora,
     lavori: [{lavoro: giro | recupero | ripasso | podcast, iniziato_at, aggiornato_at, fatti, totale, fase, edizione}],
     prossimo: {giro_at (null: classification off), recupero_at (the next window's start; null: off or running now),
                podcast: {edizione, nome, bandiera, at} | null},
     modello: {stato: caricato | dormiente | irraggiungibile | spento | sconosciuto, controllato_at, ultima_risposta,
               irraggiungibile_da, secondi_medi (last hour's news, else the last round's),
               occupato (bool; null: model off or not told), richieste_in_corso (int; null: not told)},
     stanotte: {finestra, dalle, alle (tonight's window, or the next one after 06:30), in_corso, acceso, fatte,
                da_fare, totale (the archive: past news of the current version), classificate, errori (in that
                window), per_minuto (tonight's measured rate, else the nominal one), misurato, fine_stimata, notti,
                avvisi_oggi, ripasso: {acceso, da_fare (the archive read by an older version, still to read again),
                rilette, errori (tonight)}},
     ultima_ora: {classificate, errori},
     ultime: [{id, titolo, simbolo, tipo, grave, esito, classificata}] (the 5 newest classified, round or backfill),
     regista: the GPU's queue (`newsllm.regista.stato`: the bench holding the card, the model loaded, the requests
              running and waiting by job, the last switches and today's count; {attivo: false} without Redis)}

The archive counts cost a scan of the news: cached ARCHIVE_TTL_S in Redis."""

import json
import logging
import math
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.jobs.runs import job_done
from smtrading.newsllm import adesso, classify, job, regista, settings
from smtrading.newsllm.alerts import alerts_today
from smtrading.newsllm.client import LocalLlm
from smtrading.newsllm.models import NewsClassification
from smtrading.podcast import job as podcast_job
from smtrading.podcast.edizioni import EDIZIONI
from smtrading.storico.dati_models import NewsRow

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
ARCHIVE_KEY = "gpu:adesso:archivio"
ARCHIVE_TTL_S = 60
BUSY_KEY = "gpu:adesso:occupato"
BUSY_TTL_S = 5
LATEST = 5
NIGHT_MIN = (job.BACKFILL_TO.hour * 60 + job.BACKFILL_TO.minute) - (job.BACKFILL_FROM.hour * 60 +
                                                                     job.BACKFILL_FROM.minute)


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat() if t else None


def stima_fine(remaining: int, per_min: float, start: datetime, end: datetime) -> dict[str, Any]:
    """When the archive is done at `per_min`, working from `start` to tonight's `end` then whole windows: the time
    when it is tonight, else the nights it takes (null: no rate to tell)."""
    if remaining <= 0:
        return {"fine_stimata": None, "notti": 0}
    if per_min <= 0:
        return {"fine_stimata": None, "notti": None}
    minutes = remaining / per_min
    tonight = max((end - start).total_seconds() / 60, 0)
    if minutes <= tonight:
        return {"fine_stimata": _iso(start + timedelta(minutes=minutes)), "notti": 1}
    return {"fine_stimata": None, "notti": 1 + math.ceil((minutes - tonight) / NIGHT_MIN)}


def _window(now: datetime) -> tuple[datetime, datetime]:
    """Tonight's backfill window (Rome), or the next one once tonight's is over."""
    local = now.astimezone(ROME)
    day = local.date() if local.time() < job.BACKFILL_TO else local.date() + timedelta(days=1)
    return (datetime.combine(day, job.BACKFILL_FROM, tzinfo=ROME), datetime.combine(day, job.BACKFILL_TO, tzinfo=ROME))


async def _archive(session: AsyncSession, redis: Any, version: str, now: datetime) -> tuple[int, int]:
    try:
        raw = await redis.get(ARCHIVE_KEY)
        if raw:
            v = json.loads(raw)
            if v.get("version") == version:
                return int(v["fatte"]), int(v["da_fare"])
    except Exception:
        log.debug("gpu adesso: archive cache not readable", exc_info=True)
    fatte = int(await session.scalar(
        select(func.count()).select_from(NewsClassification).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(NewsClassification.version == version, NewsRow.first_seen_at < now - classify.RECENT)) or 0)
    da_fare = await classify.backlog_length(session, version, now)
    try:
        await redis.set(ARCHIVE_KEY, json.dumps({"version": version, "fatte": fatte, "da_fare": da_fare}),
                        ex=ARCHIVE_TTL_S)
    except Exception:
        log.debug("gpu adesso: archive cache not written", exc_info=True)
    return fatte, da_fare


async def _ripasso_left(session: AsyncSession, redis: Any, version: str, now: datetime) -> int:
    """The ripasso's work left, cached ARCHIVE_TTL_S like the archive counts."""
    key = ARCHIVE_KEY + ":ripasso"
    try:
        raw = await redis.get(key)
        if raw:
            v = json.loads(raw)
            if v.get("version") == version:
                return int(v["da_fare"])
    except Exception:
        log.debug("gpu adesso: ripasso cache not readable", exc_info=True)
    left = await classify.ripasso_length(session, version, now)
    try:
        await redis.set(key, json.dumps({"version": version, "da_fare": left}), ex=ARCHIVE_TTL_S)
    except Exception:
        log.debug("gpu adesso: ripasso cache not written", exc_info=True)
    return left


async def _next_podcast(session: AsyncSession, sw: dict[str, bool], now: datetime) -> dict[str, Any] | None:
    if not sw.get("podcast", True):
        return None
    local = now.astimezone(ROME)
    for d in range(8):
        day: date = local.date() + timedelta(days=d)
        for ed in sorted(EDIZIONI.values(), key=lambda e: e.ora):
            if not sw.get(f"podcast_{ed.codice}", True):
                continue
            at = datetime.combine(day, ed.ora, tzinfo=ROME)
            if d == 0:
                if local.time() >= ed.limite:
                    continue
                if local >= at and await job_done(session, podcast_job.job_name(ed), day.isoformat()):
                    continue
            if not podcast_job.trading_day(ed, day):
                continue
            return {"edizione": ed.codice, "nome": ed.nome, "bandiera": ed.bandiera, "at": _iso(at)}
    return None


async def _busy(session: AsyncSession, redis: Any, sw: dict[str, bool]) -> dict[str, Any]:
    unknown: dict[str, Any] = {"occupato": None, "richieste_in_corso": None}
    if not sw[settings.MASTER]:
        return unknown
    try:
        raw = await redis.get(BUSY_KEY)
        if raw:
            return {**unknown, **json.loads(raw)}
    except Exception:
        log.debug("gpu adesso: busy cache not readable", exc_info=True)
    try:
        prep = await gateway.prepare_source(session, settings.CONNECTOR)
        async with gateway.client_factory() as http:
            out = await gateway.build(LocalLlm, prep.config, http).occupato()  # type: ignore[attr-defined]
    except SMTError:
        return unknown
    except Exception:
        log.debug("gpu adesso: busy not read", exc_info=True)
        out = unknown
    try:
        await redis.set(BUSY_KEY, json.dumps(out), ex=BUSY_TTL_S)
    except Exception:
        log.debug("gpu adesso: busy cache not written", exc_info=True)
    return out


def _model_state(sw: dict[str, bool], probe: dict[str, Any]) -> str:
    if not sw[settings.MASTER]:
        return "spento"
    if probe.get("raggiungibile") is None:
        return "sconosciuto"
    if not probe["raggiungibile"]:
        return "irraggiungibile"
    return "caricato" if probe.get("caricato") else "dormiente"


async def adesso_dto(session: AsyncSession, redis: Any, now: datetime) -> dict[str, Any]:
    sw = await settings.load_switches(session)
    st = await settings.load_state(session)
    version = await settings.current_version(session)
    probe = st.get("modello") if isinstance(st.get("modello"), dict) else {}
    cur = NewsClassification.version == version
    hour_ago = now - timedelta(hours=1)

    last = job._ts(st.get("last_round_at"))
    giro_at = None
    if sw[settings.MASTER] and sw["classificazione"]:
        giro_at = _iso(last + timedelta(seconds=job.ROUND_S)) if last else _iso(now)

    dalle, alle = _window(now)
    in_corso = dalle <= now < alle
    acceso = bool(sw[settings.MASTER] and sw["recupero"])
    ripasso_on = bool(sw[settings.MASTER] and sw["ripasso"])

    giro = st.get("ultimo_giro") if isinstance(st.get("ultimo_giro"), dict) else {}
    secs = await session.scalar(select(func.avg(NewsClassification.seconds))
                                .where(cur, NewsClassification.classified_at >= hour_ago))
    secondi = round(float(secs), 2) if secs is not None else giro.get("secondi_medi")

    counts = dict((await session.execute(
        select(NewsClassification.esito, func.count()).where(cur, NewsClassification.classified_at >= hour_ago)
        .group_by(NewsClassification.esito))).all())
    latest = (await session.execute(
        select(NewsClassification, NewsRow.title).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(cur).order_by(NewsClassification.classified_at.desc(), NewsClassification.id.desc())
        .limit(LATEST))).all()

    fatte, da_fare = await _archive(session, redis, version, now)
    night = dalle.date().isoformat()
    rec = st.get("recupero") if isinstance(st.get("recupero"), dict) else {}
    tonight = rec if rec.get("notte") == night else {}
    classificate, errori = int(tonight.get("classificate") or 0), int(tonight.get("errori") or 0)
    rip = st.get("ripasso") if isinstance(st.get("ripasso"), dict) else {}
    rip_tonight = rip if rip.get("notte") == night else {}
    elapsed = (min(now, alle) - dalle).total_seconds() / 60
    misurato = in_corso and elapsed >= 5 and classificate > 0
    per_min = round(classificate / elapsed, 1) if misurato else float(job.BACKFILL_BATCH)
    est = stima_fine(da_fare, per_min, now if in_corso else dalle, alle)
    midnight = datetime.combine(now.astimezone(ROME).date(), datetime.min.time(), tzinfo=ROME)

    return {
        "ora": _iso(now),
        "lavori": await adesso.leggi(redis),
        "prossimo": {"giro_at": giro_at,
                     "recupero_at": _iso(dalle) if (acceso or ripasso_on) and not in_corso else None,
                     "podcast": await _next_podcast(session, sw, now)},
        "modello": {"stato": _model_state(sw, probe), "controllato_at": probe.get("controllato_at"),
                    "ultima_risposta": st.get("ultima_risposta"), "irraggiungibile_da": st.get("unreachable_since"),
                    "secondi_medi": secondi, **await _busy(session, redis, sw)},
        "stanotte": {"finestra": f"{job.BACKFILL_FROM:%H:%M}–{job.BACKFILL_TO:%H:%M}", "dalle": _iso(dalle),
                     "alle": _iso(alle), "in_corso": in_corso, "acceso": acceso, "fatte": fatte, "da_fare": da_fare,
                     "totale": fatte + da_fare, "classificate": classificate, "errori": errori,
                     "per_minuto": per_min, "misurato": misurato, **est,
                     "avvisi_oggi": await alerts_today(session, midnight.astimezone(UTC)),
                     "ripasso": {"acceso": ripasso_on, "da_fare": await _ripasso_left(session, redis, version, now),
                                 "rilette": int(rip_tonight.get("classificate") or 0),
                                 "errori": int(rip_tonight.get("errori") or 0)}},
        "ultima_ora": {"classificate": int(counts.get("ok", 0)), "errori": int(counts.get("errore", 0))},
        "ultime": [{"id": c.id, "titolo": title, "simbolo": c.simbolo, "tipo": c.tipo, "esito": c.esito,
                    "grave": bool(c.grave_modello or c.grave_regola), "classificata": _iso(c.classified_at)}
                   for c, title in latest],
        "regista": await regista.stato(redis),
    }

