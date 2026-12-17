"""One episode of the podcast, end to end: the facts (`fatti`), the local model's narration (`narrazione`, optional),
the script (`copione`), the audio (`voce` service), the row in `podcast_episodes` and, when asked, the Telegram audio
(`enqueue_audio`, source `system:gpu`, category `daily`: an ordinary message, silent only in the quiet hours that
both editions avoid).

When the voice service fails the episode row says why (stato errore) and, when it had to be sent, the written
caption goes out as a plain message with a line saying the audio is missing: the evening is never silent.

`claim`: called in the sending transaction before anything is queued; False = already sent by someone else
(job_runs), nothing is queued and the row stays «pronto».

The voice B (E16, `podcast.scheda`): with the switch `podcast_voce_b` on, the episode is read by VoxCPM2 ONLY through
the bus SMMesh (one request for the whole episode, background priority behind the news, within the edition's window;
no lease, no regista, no llama-swap: contract with SMMesh 0.5.0, 17/12), the WAV made into the MP3 by the voice
service (`/codifica`). When the bus is off, refuses, fails or is late there is NO other voice (Matteo 17/12 00:25):
the episode is «errore» with the reason, the bus «attenzione» («Salute del sistema»), and on the last attempt (or an
episode asked by hand) a system alert on Telegram; the written summary goes out as with any episode without audio
(`testo_se_muto`). Off (the default) Kokoro reads it and the voice request is exactly the one of before. The engine,
why B did not read and the bus's ETA go in the row's `narrazione` (`voce`, `voce_nota`, `voce_eta_s`)."""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading import smmesh
from smtrading.common.config import get_settings
from smtrading.connectors.service import record_health
from smtrading.newsllm import adesso
from smtrading.newsllm import settings as gpu_settings
from smtrading.podcast import scheda, voce
from smtrading.podcast.copione import Copione, componi
from smtrading.podcast.edizioni import Edizione
from smtrading.podcast.fatti import Raccoglitore
from smtrading.podcast.models import PodcastEpisode
from smtrading.podcast.narrazione import narra
from smtrading.telegram.outbox import CAPTION_MAX_LEN, MAX_DOCUMENT_BYTES, enqueue, enqueue_audio
from smtrading.telegram.render import utf16_len

log = logging.getLogger(__name__)

SOURCE = "system:gpu"
CATEGORY = "daily"
PERFORMER = "SMTrading"
NO_AUDIO = "🎙️ Il podcast di stasera è senza voce (servizio audio non disponibile): ecco il riassunto scritto."
NO_AUDIO_B = ("🎙️ Il podcast di stasera è senza voce (voce B tramite SMMesh non disponibile, nessun'altra voce): "
              "ecco il riassunto scritto.")

Claim = Callable[[AsyncSession], Awaitable[bool]]


@dataclass
class Esito:
    episodio_id: int
    stato: str
    durata_s: float | None
    errore: str | None
    copione: Copione


def _file_name(ed: Edizione, giorno) -> str:
    return f"smtrading-{ed.nome.lower().replace(' ', '-')}-{giorno.isoformat()}.mp3"


def _caption(text: str) -> str:
    while utf16_len(text) > CAPTION_MAX_LEN:
        text = text[:-20].rstrip() + "…"
    return text


def _orologio() -> float:
    """Epoch seconds (the tests move it)."""
    return time.time()


async def voce_b_accesa(sm: async_sessionmaker[AsyncSession]) -> bool:
    try:
        async with sm() as s:
            return bool((await gpu_settings.load_switches(s)).get(scheda.SWITCH, False))
    except Exception:
        log.warning("podcast: switch %s unreadable, taken as off (Kokoro)", scheda.SWITCH, exc_info=True)
        return False


@dataclass
class EsitoB:
    audio: voce.Audio | None
    nota: str | None = None  # why the voice B did not read it (None: it did)
    eta_s: float | None = None  # the bus's estimate before the request (GET /smmesh/v1/eta), when it gave one
    eta_risposta_s: float | None = None  # X-Smmesh-Eta on the bus's answer
    nodo: str | None = None  # X-Smmesh-Node on the bus's answer


def _salute_b(e: scheda.VoceBNonDisponibile) -> str:
    """The bus's health after a failed voice B: main's words for a pause (node not reachable, no node for the
    model, as the local model's rounds write them), else the voice B's reason."""
    if isinstance(e.causa, smmesh.NessunNodo):
        return smmesh.nessun_nodo(scheda.MOTORE)
    if isinstance(e.causa, smmesh.ModelloInScaricamento):
        return smmesh.scaricando(scheda.MOTORE)
    if isinstance(e.causa, smmesh.NodoSpento):
        return smmesh.NODO_NON_RAGGIUNGIBILE
    if isinstance(e.causa, smmesh.ModelloTroppoGrande):  # rules v3: a clear error, not asked again
        return str(e.causa)
    return f"SMMesh: voce B del podcast non riuscita ({str(e)[:300]})"


async def _segna_bus(sm: async_sessionmaker[AsyncSession], ok: bool, nota: str | None) -> None:
    """The bus's health on «Salute del sistema» (section SMMesh): «attenzione» with `nota` (`_salute_b`)."""
    try:
        async with sm() as s, s.begin():
            await record_health(s, smmesh.CONNECTOR, ok, None if ok else nota)
    except Exception:  # the health is a sign, never the episode's end
        log.warning("podcast: SMMesh health not written", exc_info=True)


async def _voce_b(sm: async_sessionmaker[AsyncSession], http: httpx.AsyncClient, url: str, ed: Edizione,
                  now: datetime, origine: str, segmenti: list[dict[str, str]], seed: int) -> EsitoB:
    """The episode read by the voice B through the bus SMMesh, or why not (then the episode has no audio: no other
    voice, Matteo 17/12)."""
    async with sm() as s:
        mesh, guasto = await smmesh.carica(s)
    if guasto is not None:  # on, settings unusable (main M1): nothing sent, the reason on the episode
        return EsitoB(None, guasto[:300])
    if mesh is None:
        return EsitoB(None, "bus SMMesh spento o senza chiave: la voce B passa solo dal bus")
    f = scheda.finestra(ed, now, origine)
    try:
        b = await smmesh.con_battito(scheda.leggi(http, mesh, ed.codice, segmenti, seed, f, clock=_orologio))
    except scheda.VoceBNonDisponibile as e:
        log.warning("podcast %s: voice B not read, no audio (%s)", ed.codice, e)
        if not isinstance(e, scheda.TroppoTardi):
            await _segna_bus(sm, False, _salute_b(e))
        return EsitoB(None, str(e)[:300], e.eta_s)
    except Exception as e:  # whatever breaks, the episode's row says why
        log.warning("podcast %s: voice B failed, no audio", ed.codice, exc_info=True)
        return EsitoB(None, f"voce B non riuscita ({type(e).__name__})")
    if b.eta_risposta_s is not None:
        log.info("podcast %s: voice B back, the bus's ETA header %.0f s", ed.codice, b.eta_risposta_s)
    await _segna_bus(sm, True, None)
    try:
        audio = await voce.codifica(http, url, b.wav, segmenti_s=b.segmenti_s)
    except voce.VoceError as e:
        log.warning("podcast %s: voice B read, MP3 not made (%s)", ed.codice, e)
        return EsitoB(None, str(e)[:300], b.eta_s, b.eta_risposta_s, b.nodo)
    log.info("podcast %s: voice B through SMMesh", ed.codice)
    return EsitoB(audio, None, b.eta_s, b.eta_risposta_s, b.nodo)


def _avviso_b(ed: Edizione, giorno: Any, nota: str, eta_s: float | None, testo_inviato: bool) -> str:
    """The system alert of an episode left without the voice B (no other voice reads it)."""
    coda = scheda.in_coda(eta_s)
    return (f"⚠️ Podcast {ed.nome} del {giorno:%d/%m}: la voce B (VoxCPM2 tramite SMMesh) non è riuscita: {nota}"
            f"{f' (prima della richiesta il bus stimava: {coda})' if coda else ''}. Nessun ripiego su un'altra voce: "
            + ("è uscito solo il riassunto scritto." if testo_inviato else "la puntata audio non c'è.")
            + " Controlla il nodo SMMesh e il servizio voce (pagina «Salute del sistema»).")


@adesso.seguito  # the panel «Adesso» of «Elaborazioni GPU»: the episode in preparation and its phase
async def genera(sm: async_sessionmaker[AsyncSession], redis: Any, qs: Any, http: httpx.AsyncClient,
                 ed: Edizione, now: datetime, *, invia: bool, origine: str, claim: Claim | None = None,
                 voce_url: str | None = None, usa_modello: bool = True, testo_se_muto: bool = True,
                 voce_b: bool | None = None) -> Esito:
    """`testo_se_muto` False: without audio nothing is claimed nor queued (the job retries later).
    `voce_b` None: the switch `podcast_voce_b` decides."""
    fatti = await Raccoglitore(sm, redis, qs).raccogli(ed, now)
    await adesso.avanza(redis, "podcast", fase="testo")
    narrazione = await narra(sm, redis, fatti) if usa_modello else {}
    copione = componi(fatti, narrazione)
    audio: voce.Audio | None = None
    errore: str | None = None
    await adesso.avanza(redis, "podcast", fase="voce")
    url = voce_url or get_settings().voce_url
    seed = int(fatti.giorno.strftime("%Y%m%d"))
    b: EsitoB | None = None
    try:
        if voce_b if voce_b is not None else await voce_b_accesa(sm):
            # the voice B ONLY through the bus: when it fails the episode has no audio (no Kokoro, Matteo 17/12)
            b = await _voce_b(sm, http, url, ed, now, origine, copione.as_json(), seed)
            if b.audio is None:
                errore = f"voce B: {b.nota}"[:500]
            audio = b.audio
        else:
            audio = await voce.episodio(http, url, ed.codice, copione.as_json(), seed=seed)
        if audio is not None and len(audio.mp3) > MAX_DOCUMENT_BYTES:
            errore, audio = f"audio troppo grande ({len(audio.mp3)} byte)", None
    except voce.VoceError as e:
        errore = str(e)[:500]
    if errore:
        log.warning("podcast %s %s: no audio (%s)", ed.codice, fatti.giorno, errore)
    durata = float(audio.durata_s) if audio and audio.durata_s is not None else None
    await adesso.avanza(redis, "podcast", fase="invio" if invia else "salvataggio")
    async with sm() as s, s.begin():
        row = PodcastEpisode(
            edizione=ed.codice, giorno=fatti.giorno, stato="errore" if audio is None else "pronto",
            titolo=copione.titolo, copione=copione.as_json(), sommario=copione.sommario,
            narrazione={"parti": sorted(narrazione), "mancanti": fatti.mancanti,
                        "frasi_modello": sum(1 for x in narrazione.get("notizie") or [] if x),
                        "voce": scheda.MOTORE if b is not None else "kokoro",
                        **({"voce_nota": b.nota} if b is not None and b.nota else {}),
                        **({"voce_eta_s": round(b.eta_s)} if b is not None and b.eta_s is not None else {}),
                        **({"voce_eta_risposta_s": round(b.eta_risposta_s)}
                           if b is not None and b.eta_risposta_s is not None else {}),
                        **({"voce_nodo": b.nodo} if b is not None and b.nodo else {})},
            durata_s=audio.durata_s if audio else None, segmenti_s=audio.segmenti_s if audio else None,
            audio=audio.mp3 if audio else None, audio_bytes=len(audio.mp3) if audio else None,
            errore=errore, origine=origine)
        s.add(row)
        await s.flush()
        puo = invia and (audio is not None or testo_se_muto)
        preso = puo and (claim is None or await claim(s))
        if preso:
            if audio is not None:
                out = await enqueue_audio(
                    s, source=SOURCE, category=CATEGORY, level="info", caption=_caption(copione.sommario),
                    filename=_file_name(ed, fatti.giorno), content=audio.mp3, title=copione.titolo,
                    performer=PERFORMER, duration_s=round(durata) if durata else None)
                row.stato = "inviato"
            else:
                out = await enqueue(s, source=SOURCE, category=CATEGORY, level="info",
                                    text=f"{NO_AUDIO_B if b is not None else NO_AUDIO}\n\n{copione.sommario}")
            row.outbox_id = out.id
        if b is not None and b.audio is None and testo_se_muto and not (puo and not preso):
            # the last attempt (or an episode asked by hand) without the voice B: a problem, said clearly (not
            # when another run already sent the day's episode: the claim refused)
            await enqueue(s, source=SOURCE, category="system", level="warning",
                          text=_avviso_b(ed, fatti.giorno, b.nota or "motivo sconosciuto", b.eta_s,
                                         row.outbox_id is not None))
        rid = row.id
        stato = row.stato
    log.info("podcast %s %s: episode %s %s (%.0f s)", ed.codice, fatti.giorno, rid, stato, durata or 0)
    return Esito(rid, stato, durata, errore, copione)
