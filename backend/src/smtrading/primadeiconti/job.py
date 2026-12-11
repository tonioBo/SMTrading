"""The worker job «prima dei conti» (behind the startup gate) and the cards' store.

Every TICK_S, on weekdays from DALLE to ALLE (Rome): with the master switch `modello` and `prima_dei_conti` on and a
model chosen for the job `prima_dei_conti` on «Elaborazioni GPU» (none by default: then nothing, and the status says
so), the titles held or with a resting entry order on the real-money portfolios, then the symbols of the agents'
watchlists (`fatti.titoli`, capped) are looked up in the earnings calendar (`router.get_calendar`, the source of the
MCP tool get_earnings_calendar, a year back for the surprises); for each report in `fatti.finestra` one card per
(symbol, report date): the facts, then the model's summary (`modello.sintetizza`). A model that does not answer
leaves the card with the facts only and is asked again at the next passes (at most MAX_TENTATIVI). With
`prima_dei_conti_telegram` on, the card goes to Telegram once, when it is final (category live, origin gpu, silent at
night).

Store (no migration): `app_settings` SCHEDE_KEY {"<SYMBOL>|<date>": card} (cards KEEP_DAYS days past their report are
dropped) and STATO_KEY {esito, at, titoli?, schede?, modello?}. The cards are read by the MCP tool get_earnings_brief
(`per_agente`): the model's text is the same for every agent and carries no portfolio data; the positions with stop and
target are computed at read time for the agent's own portfolios only, its watchlists likewise (owner decision of
11/12). Nothing here writes orders or risk settings."""

import asyncio
import dataclasses
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.agents.models import AgentPortfolio
from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.newsllm import settings as gpu_settings
from smtrading.newsllm.client import LlmRejected, LlmUnavailable
from smtrading.primadeiconti import fatti, modello
from smtrading.telegram.outbox import LIVE_CATEGORY, enqueue
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
LAVORO = "prima_dei_conti"
SWITCH = "prima_dei_conti"
SWITCH_TELEGRAM = "prima_dei_conti_telegram"
SCHEDE_KEY = "primadeiconti.schede"
STATO_KEY = "primadeiconti.stato"
TICK_S = 300
DALLE, ALLE = time(18, 15), time(23, 0)
MAX_TENTATIVI = 3
KEEP_DAYS = 4
TIMEOUT_S = 150.0
SOURCE = "system:gpu"
NON_RAGGIUNGIBILE = "modello non raggiungibile"
NESSUN_TITOLO = "nessun titolo da seguire"
NOTA = ("Scheda «prima dei conti» preparata dal modello locale: i numeri vengono dalle fonti di SMTrading (calendario "
        "dei risultati, notizie, documenti, posizioni) e sono controllati; la sintesi è l'opinione di un modello "
        "piccolo, da verificare. È un'informazione, mai un segnale d'ordine.")
STATI = {"spento": "lavoro spento (interruttore «prima dei conti» o modello locale spenti)",
         "nessun modello scelto": "nessun modello scelto per il lavoro «prima dei conti»: la scheda non viene "
                                  "preparata",
         NESSUN_TITOLO: "nessun titolo in posizione o con un ordine d'ingresso sui conti reali, nessuno nelle liste "
                        "d'osservazione degli agenti"}


async def load_schede(session: AsyncSession) -> dict[str, dict[str, Any]]:
    raw = await gpu_settings._get(session, SCHEDE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


async def load_stato(session: AsyncSession) -> dict[str, Any]:
    raw = await gpu_settings._get(session, STATO_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


async def _save(session: AsyncSession, stato: dict[str, Any], schede: dict[str, Any] | None = None) -> None:
    await gpu_settings._put(session, STATO_KEY, stato)
    if schede is not None:
        await gpu_settings._put(session, SCHEDE_KEY, schede)


def _final(card: dict[str, Any]) -> bool:
    return (card.get("sintesi") is not None or card.get("sintesi_esito") != NON_RAGGIUNGIBILE
            or int(card.get("tentativi") or 0) >= MAX_TENTATIVI)


class PrimaDeiContiJob:
    def __init__(self, sm: async_sessionmaker[AsyncSession], redis: Any, router: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), tick_s: float = TICK_S) -> None:
        self._sm, self._redis, self._router = sm, redis, router
        self._clock = clock
        self._tick_s = tick_s

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.warning("prima dei conti: tick failed", exc_info=True)
            await job_tick()
            await asyncio.sleep(self._tick_s)

    async def _stop(self, now: datetime, esito: str, **extra: Any) -> dict[str, Any]:
        stato = {"esito": esito, "at": now.isoformat(), **extra}
        async with self._sm() as s:
            await _save(s, stato)
            await s.commit()
        return stato

    async def tick(self) -> dict[str, Any] | None:
        """The status written in this pass; None outside the working hours."""
        now = self._clock()
        local = now.astimezone(ROME)
        if local.weekday() >= 5 or not (DALLE <= local.time().replace(tzinfo=None) < ALLE):
            return None
        today = local.date()
        async with self._sm() as s:
            sw = await gpu_settings.load_switches(s)
            if not (sw.get(gpu_settings.MASTER) and sw.get(SWITCH)):
                await _save(s, {"esito": "spento", "at": now.isoformat()})
                await s.commit()
                return {"esito": "spento"}
            model = await gpu_settings.job_model(s, LAVORO)
            if model is None:
                await _save(s, {"esito": "nessun modello scelto", "at": now.isoformat()})
                await s.commit()
                return {"esito": "nessun modello scelto"}
            targets = await fatti.titoli(s, self._redis)
            version = await gpu_settings.current_version(s)
            schede = await load_schede(s)
        if not targets:
            return await self._stop(now, NESSUN_TITOLO, modello=model)
        start, end = fatti.finestra(today)
        try:
            events = await self._router.get_calendar(sorted(targets), today - timedelta(days=fatti.HISTORY_DAYS), end)
        except Exception as e:
            log.warning("prima dei conti: earnings calendar not readable", exc_info=True)
            return await self._stop(now, "calendario dei risultati non leggibile", errore=type(e).__name__[:80],
                                    modello=model)
        upcoming = fatti.prossimi(list(events or []), start, end)
        keep_from = (today - timedelta(days=KEEP_DAYS)).isoformat()
        schede = {k: v for k, v in schede.items() if str(v.get("data_conti") or "") >= keep_from}
        preparate = inviate = 0
        for sym in sorted(upcoming):
            ev = upcoming[sym]
            key = f"{sym}|{ev.date.isoformat()}"
            card = schede.get(key)
            if card is None or not _final(card):
                card = await self._prepare(sym, ev, list(events or []), targets[sym], version, model, now, card)
                schede[key] = card
                preparate += 1
            if sw.get(SWITCH_TELEGRAM) and not card.get("inviata_at") and _final(card):
                async with self._sm() as s:
                    await enqueue(s, source=SOURCE, category=LIVE_CATEGORY, level="info", text=modello.testo(card))
                    card["inviata_at"] = now.isoformat()
                    await _save(s, await load_stato(s), schede)
                    await s.commit()
                inviate += 1
        stato = {"esito": "ok", "at": now.isoformat(), "modello": model, "titoli": len(targets),
                 "conti_in_arrivo": len(upcoming), "preparate": preparate, "inviate": inviate}
        async with self._sm() as s:
            await _save(s, stato, schede)
            await s.commit()
        return stato

    async def _prepare(self, sym: str, ev: Any, events: list[Any], titolo: dict[str, Any], version: str,
                       model: str, now: datetime, old: dict[str, Any] | None) -> dict[str, Any]:
        async with self._sm() as s:
            card = await fatti.raccogli(s, symbol=sym, event=ev, events=events, titolo=titolo, version=version,
                                        now=now)
        sintesi, esito = await self._sintesi(model, modello.fatti_testo(card))
        card.update({"sintesi": sintesi, "sintesi_esito": esito, "modello": model,
                     "tentativi": int((old or {}).get("tentativi") or 0) + 1, "preparata_at": now.isoformat(),
                     "inviata_at": (old or {}).get("inviata_at")})
        return card

    async def _sintesi(self, model: str, facts: str) -> tuple[dict[str, Any] | None, str]:
        try:
            async with self._sm() as s:
                prep = await gpu_settings.prepare(s, LAVORO)
        except (SMTError, ValueError):
            return None, "modello spento"
        prep = dataclasses.replace(prep, config={**(prep.config or {}), "model": model, "timeout_s": TIMEOUT_S})
        try:
            async with gateway.use_source(prep, self._sm, self._redis) as src:
                return await modello.sintetizza(src.chat, model, facts)  # type: ignore[attr-defined]
        except (LlmUnavailable, SMTError):  # use_source turns the source's failure into an SMTError
            return None, NON_RAGGIUNGIBILE
        except LlmRejected as e:
            return None, f"richiesta rifiutata dal modello ({e})"
        except Exception:
            log.warning("prima dei conti: summary failed", exc_info=True)
            return None, "errore della sintesi"


# --- the MCP reader ----------------------------------------------------------------------------------------------

async def per_agente(session: AsyncSession, agent_id: UUID, symbol: str | None, *, redis: Any = None,
                     today: date | None = None) -> dict[str, Any]:
    """The cards an agent may see, newest report first: a card is shown when the agent holds the title on one of its
    (real-money) portfolios, has an entry order there, or has it in one of its watchlists. The positions with stop
    and target are computed now for its own portfolios only (never another portfolio's stop), the entry orders
    filtered to its portfolios, the watchlists its own; the text rendered again for those."""
    mine = select(AgentPortfolio.portfolio_id).where(AgentPortfolio.agent_id == agent_id)
    visible = {str(p) for p in await session.scalars(mine)}
    own_lists: dict[str, list[str]] = {}
    for sym, _, name in await fatti.liste(session, agent_id):
        own_lists.setdefault(sym, []).append(name)
    today = today or datetime.now(ROME).date()
    keep_from = (today - timedelta(days=KEEP_DAYS)).isoformat()
    out = []
    for card in (await load_schede(session)).values():
        sym = card.get("symbol")
        if not sym or (symbol and sym != symbol):
            continue
        if str(card.get("data_conti") or "") < keep_from:
            continue
        pos = await fatti.posizioni(session, redis, sym, mine) if visible else []
        watch = [w for w in card.get("osservazione") or [] if w.get("portfolio_id") in visible]
        lists = [{"lista": n} for n in own_lists.get(sym, [])]
        if not pos and not watch and not lists:
            continue
        c = {k: v for k, v in card.items() if k not in ("inviata_at", "tentativi")}
        c.update(posizioni=pos, osservazione=watch, liste=lists)
        c["testo"] = modello.testo(c)
        out.append(c)
    out.sort(key=lambda c: (c.get("data_conti") or "", c.get("symbol") or ""), reverse=True)
    stato = await load_stato(session)
    esito = stato.get("esito")
    return {"schede": out, "stato": {**stato, "spiegazione": STATI.get(esito)} if esito in STATI else stato,
            "nota": NOTA}
