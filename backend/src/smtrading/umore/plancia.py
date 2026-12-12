"""«Umore dei social» on the Plancia, the portal's home (owner 12/12): today's summary, Bluesky only (never Reddit).
Read only, from SMTrading's own database: no source is called. The signals themselves are `aggregate`'s; this module
only picks and orders the titles, and never raises an alert before the title has been observed long enough
(`aggregate`'s `storico_sufficiente`, counted from the day SMTrading first searched it, `servizio.observed_since`:
«storico in costruzione»)."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.connectors.models import Connector
from smtrading.umore import aggregate, servizio
from smtrading.umore.models import SocialPost

SOURCE = "social_bluesky"
SOURCE_LABEL = "Bluesky"
MAX_TITLES = 8
# the signals that make an alert on a title held on a real-money account
ALERT_SIGNALS = ("picco_menzioni", "tono_crollato")


def titoli_oggi(rows: dict[str, list[aggregate.Lettura]], *, observed: dict[str, date | None], held: set[str],
                today: date, limit: int) -> list[dict[str, Any]]:
    """The titles talked about on `today`, `rows` per symbol (reaching BASELINE_DAYS before `today`), `observed` the
    day each was first observed (`servizio.observed_since`; missing: never). Each {simbolo, in_portafoglio (held on a
    real-money account), storico (`storico_sufficiente`: observed at least MIN_BASELINE_DAYS), avviso (held, with
    enough history and an ALERT_SIGNALS signal), menzioni, tono_medio, media_30g, rapporto, segnali (none while the
    history is being built)}; the alerts first, then any signal, then the held ones, then the most mentioned; no
    mention today: left out; at most `limit`."""
    out = []
    for sym, readings in rows.items():
        (day,) = aggregate.giorni(readings, start=today, end=today, osservato_dal=observed.get(sym))
        if not day["menzioni"]:
            continue
        mine = sym in held
        history = bool(day["storico_sufficiente"])
        segnali = day["segnali"] if history else []
        out.append({"simbolo": sym, "in_portafoglio": mine, "storico": history,
                    "avviso": mine and any(s in segnali for s in ALERT_SIGNALS),
                    "menzioni": day["menzioni"], "tono_medio": day["tono_medio"], "media_30g": day["media_30g"],
                    "rapporto": day["rapporto"], "segnali": segnali})
    out.sort(key=lambda t: (not t["avviso"], not t["segnali"], not t["in_portafoglio"], -t["menzioni"], t["simbolo"]))
    return out[:limit]


async def riepilogo(session: AsyncSession, now: datetime) -> dict[str, Any]:
    """Today (Rome), Bluesky only: {fonte, acceso (its connector is on), oggi: {raccolti (posts collected today),
    letti (read by the model today, ok)}, titoli (`titoli_oggi`)}."""
    today = servizio.day_of(now)
    midnight = datetime.combine(today, time(0), tzinfo=servizio.ROME).astimezone(UTC)
    since = datetime.combine(today - timedelta(days=aggregate.BASELINE_DAYS + 1), time(0), tzinfo=UTC)
    src = SocialPost.fonte == SOURCE
    rows = (await session.execute(select(SocialPost.simbolo, SocialPost.postato_at, SocialPost.tono, SocialPost.voce,
                                         SocialPost.spam)
                                  .where(src, SocialPost.esito == "ok", SocialPost.tono.is_not(None),
                                         SocialPost.postato_at >= since))).all()
    by_symbol: dict[str, list[aggregate.Lettura]] = {}
    for sym, at, tono, voce, spam in rows:
        by_symbol.setdefault(sym, []).append(
            aggregate.Lettura(giorno=servizio.day_of(at), tono=int(tono), voce=bool(voce), spam=bool(spam)))
    raccolti = await session.scalar(select(func.count()).select_from(SocialPost)
                                    .where(src, SocialPost.letto_at >= midnight))
    letti = await session.scalar(select(func.count()).select_from(SocialPost)
                                 .where(src, SocialPost.esito == "ok", SocialPost.valutato_at >= midnight))
    acceso = await session.scalar(select(Connector.enabled).where(Connector.name == SOURCE))
    return {"fonte": SOURCE_LABEL, "acceso": bool(acceso),
            "oggi": {"raccolti": int(raccolti or 0), "letti": int(letti or 0)},
            "titoli": titoli_oggi(by_symbol, observed={sym: await servizio.observed_since(session, sym)
                                                       for sym in by_symbol},
                                  held=await servizio.real_held(session), today=today, limit=MAX_TITLES)}
