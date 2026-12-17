"""The podcast's voice B (E16, VoxCPM2, Matteo's choice of 15/12) through the GPU's bus SMMesh, behind the switch
`podcast_voce_b` («Elaborazioni GPU», OFF by default: off, the episode is read by Kokoro on the CPU exactly as before).

Rules: «Le regole per i software che usano SMMesh» v1 of 17/12 (smbus `docs/collegare-un-progetto.md`, the general
rules win over the SMTrading guide), contract with SMMesh 0.5.0 (17/12; Matteo 16/12: the apps that use SMMesh «non
devono sapere nulla: mandano i lavori e tornano i risultati»): SMTrading sends ONE request for the whole episode to the bus, `POST /v1/audio/speech` with the
project's key and a background priority (`smmesh.Mesh.headers`, the podcast's job: class «fondo», behind the news),
and gets back the mixed episode as `audio/wav`. No lease, no regista, no llama-swap `/unload`: the node queues the
request, frees the card for VoxCPM2 and gives it back (its own business). The WAV becomes the MP3 in the `voce`
service (`voce.codifica`, CPU).

When the bus is not there (connector off or without its key), answers 503/any error, times out or refuses the
connection: `VoceBNonDisponibile`, and NO other voice reads the episode (Matteo 17/12 00:25: «se mesh non risponde non
fare niente, non usare Kokoro, è un problema e va segnalato»): `servizio.genera` marks the episode «errore» with the
reason, the bus «attenzione» and sends a system alert. Kokoro only reads with the switch off.

ETA (contract SMMesh 17/12, an estimate to show and record, not a promise; it never changes the deadlines):
- before sending the work, `stima`: `GET /smmesh/v1/eta?model=voxcpm2&route=/v1/audio/speech` with the key and the
  same priority -> `{"model", "eta_s", "node"}` (404 model_not_found, 503 no_node_available). Short timeout; any
  failure is only logged and the request goes anyway. It is the «pronta tra ~N min» of the logs, the episode's row
  (`voce_eta_s`) and the alert (`VoceB.eta_s`, `VoceBNonDisponibile.eta_s`);
- every successful answer of the bus carries ETA_HEADER (whole seconds; absent on 4xx/503): recorded as
  `VoceB.eta_risposta_s` (row: `voce_eta_risposta_s`).

Deadlines (`finestra`): the scheduled episode must leave room for Kokoro before the edition's `limite`
(MARGINE_KOKORO, now only a margin for the mix and the send): the voice B should be back by `voce_entro`, but the
request reads at least 15 minutes (smmesh.lettura_s, Matteo 17/12: an episode started before the limite is sent
whenever it comes); its wait in the node's queue
(X-Smmesh-Max-Wait) ends at `turno_entro`, early enough for VoxCPM2 to finish (DURATA_VOX). Wall Street: queue by
22:43, voice by 22:49, limite 22:55; Europa: 19:48 / 19:54. An episode asked by hand has FINESTRA_RICHIESTA from now."""

import json
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from smtrading import smmesh
from smtrading.podcast.edizioni import Edizione

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
SWITCH = "podcast_voce_b"
LAVORO = "podcast"  # the regista's job whose class gives the bus's priority («fondo») and longest wait (480 s)
MOTORE = "voxcpm2"  # the model's name on the bus (the voice service's GET /v1/models)
VOCE = "b"
PERCORSO = "/v1/audio/speech"
MARGINE_KOKORO = timedelta(minutes=6)  # Kokoro on the CPU: ~2 min for a 4-minute episode, + the mix and the send
DURATA_VOX = timedelta(minutes=6)  # VoxCPM2: load + compile ~1.2-2.4 min, ~53 s per minute of audio
FINESTRA_RICHIESTA = timedelta(minutes=20)  # an episode asked by hand: the voice B within this from now
WAV_TIPI = {"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"}
ETA_HEADER = "X-Smmesh-Eta"  # whole seconds, on every successful answer of the bus (contract SMMesh 17/12)
ETA_PERCORSO = "/smmesh/v1/eta"
ETA_TIMEOUT_S = 3.0  # the estimate before the work: short, its failure never stops the request


class VoceBNonDisponibile(Exception):
    """The voice B did not come back in time (or the bus refused it): plain Italian; the episode has no audio (no
    other voice). `eta_s`: the bus's estimate asked before the request (`stima`), when it gave one; `causa`: the
    bus's error (`smmesh.NodoSpento`, `NessunNodo`, `ModelloInScaricamento`, `ChiaveRifiutata`, `MeshError`), None when it is not the bus's."""

    def __init__(self, message: str, eta_s: float | None = None, *,
                 causa: smmesh.MeshError | None = None) -> None:
        super().__init__(message)
        self.eta_s = eta_s
        self.causa = causa


class TroppoTardi(VoceBNonDisponibile):
    """Past the window before asking the bus (not the bus's fault: its health is not touched)."""


def eta_di(r: httpx.Response) -> float | None:
    """The bus's ETA (ETA_HEADER, seconds >= 0); None when absent or not a number."""
    try:
        v = float(r.headers.get(ETA_HEADER, ""))
    except ValueError:
        return None
    return v if math.isfinite(v) and v >= 0 else None


def in_coda(eta_s: float | None) -> str:
    """«in coda, pronta tra ~N min» for the logs and the alert; empty without an ETA."""
    return "" if eta_s is None else f"in coda, pronta tra ~{max(1, math.ceil(eta_s / 60))} min"


@dataclass(frozen=True)
class Finestra:
    turno_entro: float  # epoch: the request must have left the node's queue by then
    voce_entro: float  # epoch: VoxCPM2 must have finished by then (Kokoro after it, before the limite)


@dataclass(frozen=True)
class VoceB:
    wav: bytes  # the mixed episode, before the loudness
    segmenti_s: dict | None  # voice seconds per segment type, when the bus passed the header through
    eta_s: float | None = None  # the bus's estimate before the request (`stima`), when it gave one
    eta_risposta_s: float | None = None  # ETA_HEADER on the bus's answer
    nodo: str | None = None  # X-Smmesh-Node: who read it (rules v1: every answer carries it)


def finestra(ed: Edizione, now: datetime, origine: str) -> Finestra:
    if origine == "programma":
        local = now.astimezone(ROME)
        limite = datetime.combine(local.date(), ed.limite, tzinfo=ROME)
        fine = limite - MARGINE_KOKORO
    else:
        fine = now + FINESTRA_RICHIESTA
    return Finestra((fine - DURATA_VOX).timestamp(), fine.timestamp())


def corpo(edizione: str, segmenti: list[dict[str, str]], seed: int) -> dict[str, Any]:
    """The bus's request: OpenAI's speech body (`input`: the whole text, for the node's accounting) + the episode's
    script (`segmenti`, `edizione`, `seed`) read and mixed by the voice service in one request."""
    testo = "\n\n".join(t for s in segmenti if (t := (s.get("testo") or "").strip()))
    return {"model": MOTORE, "input": testo, "voice": VOCE, "response_format": "wav",
            "edizione": edizione, "seed": seed, "segmenti": segmenti}


async def stima(http: httpx.AsyncClient, mesh: smmesh.Mesh, headers: dict[str, str]) -> float | None:
    """The bus's estimate of when the voice B would be ready (seconds), asked before sending the work; None on any
    failure (only logged: the request goes anyway)."""
    try:
        r = await http.get(f"{mesh.url}{ETA_PERCORSO}", params={"model": MOTORE, "route": PERCORSO},
                           headers=headers, timeout=httpx.Timeout(ETA_TIMEOUT_S, connect=smmesh.CONNECT_TIMEOUT_S))
    except httpx.HTTPError as e:
        log.info("podcast voice B: no ETA from the bus (%s)", type(e).__name__)
        return None
    if r.status_code != 200:
        log.info("podcast voice B: no ETA from the bus (HTTP %s %s)", r.status_code, smmesh.error_code(r) or "")
        return None
    try:
        v = float(r.json().get("eta_s"))
    except (ValueError, TypeError, AttributeError):
        return None
    return v if math.isfinite(v) and v >= 0 else None


async def leggi(http: httpx.AsyncClient, mesh: smmesh.Mesh, edizione: str, segmenti: list[dict[str, str]],
                seed: int, f: Finestra, *, clock: Callable[[], float] = time.time) -> VoceB:
    """The episode read by the voice B through the bus. VoceBNonDisponibile on anything but a WAV in time."""
    now = clock()
    if now >= f.turno_entro:
        raise TroppoTardi("troppo tardi per la voce B")
    headers = mesh.headers(LAVORO, scadenza=f.turno_entro, now=now)
    eta = await stima(http, mesh, headers)
    if eta is not None:
        log.info("podcast %s voice B: %s (the bus's estimate)", edizione, in_coda(eta))
    resto = f.voce_entro - clock()  # the estimate took up to ETA_TIMEOUT_S
    if resto <= 0:
        raise TroppoTardi("troppo tardi per la voce B", eta)
    # read at least smmesh.LETTURA_LUNGA_S (15 min, Matteo 17/12; SMMesh 16/12: a shorter read cuts a long answer):
    # the episode started before the limite is sent whenever it comes, the Max-Wait header still ends at turno_entro
    lettura = smmesh.lettura_s(LAVORO, resto, 0)
    try:
        r = await http.post(f"{mesh.url}{PERCORSO}", json=corpo(edizione, segmenti, seed), headers=headers,
                            timeout=httpx.Timeout(lettura, connect=smmesh.CONNECT_TIMEOUT_S))
    except httpx.HTTPError as e:  # never the URL nor the key
        err = smmesh.failure(e)
        raise VoceBNonDisponibile(str(err), eta, causa=err) from None
    if r.status_code != 200:
        err = smmesh.rejected(r, modello=MOTORE)
        raise VoceBNonDisponibile(str(err), eta, causa=err)
    tipo = r.headers.get("content-type", "").split(";")[0].strip().lower()
    if tipo not in WAV_TIPI or r.content[:4] != b"RIFF":
        raise VoceBNonDisponibile("SMMesh: risposta senza audio WAV", eta)
    try:
        segs = json.loads(r.headers.get("x-segmenti-secondi") or "null")
    except ValueError:
        segs = None
    return VoceB(r.content, segs if isinstance(segs, dict) else None, eta, eta_di(r),
                 (r.headers.get("x-smmesh-node") or "").strip()[:100] or None)
