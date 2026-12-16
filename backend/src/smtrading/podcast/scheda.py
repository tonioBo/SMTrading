"""The card for the podcast's voice B (E16, VoxCPM2, Matteo's choice of 15/12), behind the switch `podcast_voce_b`
(«Elaborazioni GPU», OFF by default: off, the episode is read by Kokoro on the CPU exactly as before).

VoxCPM2 needs the whole 16 GB card (peak ~9.3 GB: it does not fit next to the news' model, e16 point 4), for ~5
minutes an episode (~70 s to load and compile, ~53 s of compute per minute of audio). So the voice takes ONE turn of
the card for the whole episode, as the slowest job and behind the news:

- the bus on (`smmesh` connector with its key): first it waits until no request waits in the PC node's queue (of
  any program: the news go first), then it holds the node with a lease (`smmesh.prenotazione`, the bench's way,
  guide sec. 4: it starts when the running answers end). The node does not serve VoxCPM2 (a generic engine cannot
  share the card), so the lease is only the bus's way to keep the card for us. The node off (NodoSpento): the
  regista, as every other request does; any other answer of the node: no card (the voice falls back to Kokoro);
- otherwise the regista (`regista.turno`, job `voce_podcast`, class «fondo», the «model» VOXCPM_MODELLO: not a
  llama-swap name, it marks the card as held by the voice so the news' model is reloaded after it, as a switch);
- once held, llama-swap's model is unloaded (`GET /unload`, the card's memory for VoxCPM2); a failure is only logged:
  the voice service checks the free memory itself and refuses (503) when it is not enough.

While the voice reads, a news request waits for the card (the regista: its class's wait then a skipped round; the bus:
503 queue_timeout): at most the episode's ~5 minutes. That is the priority decision of e16 point 4, Matteo's.

Deadlines (`finestra`): the scheduled episode must leave room for Kokoro before the edition's `limite`
(MARGINE_KOKORO); the turn must come early enough for VoxCPM2 to finish (DURATA_VOX). An episode asked by hand has
FINESTRA_RICHIESTA from now. When the card does not come in time: `SchedaNonDisponibile`, and the episode is read by
Kokoro (`servizio.genera`)."""

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from smtrading import smmesh
from smtrading.newsllm import regista
from smtrading.podcast.edizioni import Edizione

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
SWITCH = "podcast_voce_b"
LAVORO = "voce_podcast"
VOXCPM_MODELLO = "voxcpm2"  # the regista's name of the card held by the voice (llama-swap does not serve it)
MOTORE = "voxcpm2"  # the voice service's engine
MARGINE_KOKORO = timedelta(minutes=6)  # Kokoro on the CPU: ~2 min for a 4-minute episode, + the mix and the send
DURATA_VOX = timedelta(minutes=6)  # VoxCPM2: load + compile ~1.2-2.4 min, ~53 s per minute of audio
FINESTRA_RICHIESTA = timedelta(minutes=20)  # an episode asked by hand: the card within this from now
LEASE_MINUTI = 15
CODA_POLL_S = 5.0
UNLOAD_TIMEOUT_S = 15.0


class SchedaNonDisponibile(Exception):
    """The card did not come in time (or the bus refused it): plain Italian; the voice goes to Kokoro."""


@dataclass(frozen=True)
class Finestra:
    turno_entro: float  # epoch: the card must be held by then
    voce_entro: float  # epoch: VoxCPM2 must have finished by then (Kokoro after it, before the limite)


def finestra(ed: Edizione, now: datetime, origine: str) -> Finestra:
    if origine == "programma":
        local = now.astimezone(ROME)
        limite = datetime.combine(local.date(), ed.limite, tzinfo=ROME)
        fine = limite - MARGINE_KOKORO
    else:
        fine = now + FINESTRA_RICHIESTA
    return Finestra((fine - DURATA_VOX).timestamp(), fine.timestamp())


async def scarica_llama_swap(http: httpx.AsyncClient, llm_url: str) -> bool:
    """llama-swap's models out of the card (`GET /unload`); False (logged) on any failure."""
    try:
        r = await http.get(f"{llm_url.rstrip('/')}/unload", timeout=httpx.Timeout(UNLOAD_TIMEOUT_S, connect=2.0))
    except httpx.HTTPError as e:
        log.warning("podcast voice: llama-swap not unloaded (%s)", type(e).__name__)
        return False
    if r.status_code >= 400:
        log.warning("podcast voice: llama-swap not unloaded (HTTP %s)", r.status_code)
        return False
    return True


async def coda_vuota(http: httpx.AsyncClient, mesh: smmesh.Mesh, entro: float, *,
                     clock: Callable[[], float] = time.time,
                     sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
    """Behind the news: returns when no request waits in the PC node's queue. SchedaNonDisponibile at `entro`, or
    when the PC is paused / not among the project's nodes; NodoSpento passes through."""
    while True:
        node = await smmesh.nodo(http, mesh)
        if node is None:
            raise SchedaNonDisponibile(f"SMMesh: il nodo {mesh.node} non è tra i nodi del progetto")
        if node.get("paused") or node.get("online") is False:
            raise SchedaNonDisponibile("SMMesh: PC in pausa o fuori orario")
        if not smmesh.carico(node)["in_coda"]:
            return
        if clock() >= entro:
            raise SchedaNonDisponibile("SMMesh: la coda della scheda non si è svuotata in tempo")
        await sleep(CODA_POLL_S)


@contextlib.asynccontextmanager
async def turno_voce(http: httpx.AsyncClient, redis: Any, *, mesh: smmesh.Mesh | None, llm_url: str,
                     entro: float, clock: Callable[[], float] = time.time,
                     sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> AsyncIterator[str]:
    """The card held for the voice while the body runs; yields the way it was obtained («smmesh» | «regista»).
    SchedaNonDisponibile when it does not come by `entro` (nothing is held then)."""
    if clock() >= entro:
        raise SchedaNonDisponibile("troppo tardi per la voce sulla scheda")
    async with contextlib.AsyncExitStack() as stack:
        via = None
        if mesh is not None:
            try:
                await coda_vuota(http, mesh, entro, clock=clock, sleep=sleep)
                await stack.enter_async_context(smmesh.prenotazione(http, mesh, minuti=LEASE_MINUTI))
                via = "smmesh"
            except smmesh.NodoSpento:
                log.info("podcast voice: SMMesh node off, the regista's turn")
            except smmesh.MeshError as e:
                raise SchedaNonDisponibile(str(e)) from None
        if via is None:
            try:
                await stack.enter_async_context(regista.turno(redis, LAVORO, VOXCPM_MODELLO, scadenza=entro))
            except regista.Rinuncia as e:
                raise SchedaNonDisponibile(str(e)) from None
            via = "regista"
        await scarica_llama_swap(http, llm_url)
        yield via
