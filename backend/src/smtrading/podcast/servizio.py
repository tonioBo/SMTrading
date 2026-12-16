"""One episode of the podcast, end to end: the facts (`fatti`), the local model's narration (`narrazione`, optional),
the script (`copione`), the audio (`voce` service), the row in `podcast_episodes` and, when asked, the Telegram audio
(`enqueue_audio`, source `system:gpu`, category `daily`: an ordinary message, silent only in the quiet hours that
both editions avoid).

When the voice service fails the episode row says why (stato errore) and, when it had to be sent, the written
caption goes out as a plain message with a line saying the audio is missing: the evening is never silent.

`claim`: called in the sending transaction before anything is queued; False = already sent by someone else
(job_runs), nothing is queued and the row stays «pronto».

The voice B (E16, `podcast.scheda`): with the switch `podcast_voce_b` on, the episode is first read by VoxCPM2 on the
card (one turn for the whole episode, behind the news, within the edition's window); when the card does not come in
time or the voice service fails, it is read by Kokoro on the CPU as before: the episode goes out anyway. Off (the
default) the voice request is exactly the one of before. The engine used, and why B was not, go in the row's
`narrazione` (`voce`, `voce_nota`)."""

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
from smtrading.connectors.service import get_connector_config
from smtrading.newsllm import adesso, client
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
        log.warning("podcast: switch %s unreadable, Kokoro", scheda.SWITCH, exc_info=True)
        return False


async def _voce_scheda(sm: async_sessionmaker[AsyncSession], redis: Any, http: httpx.AsyncClient, url: str,
                       ed: Edizione, now: datetime, origine: str, segmenti: list[dict[str, str]],
                       seed: int) -> tuple[voce.Audio | None, str | None]:
    """(the audio read by VoxCPM2 on the card, None) or (None, why not)."""
    async with sm() as s:
        mesh = await smmesh.load(s)
        try:
            cfg = await get_connector_config(s, gpu_settings.CONNECTOR)
        except Exception:  # noqa: BLE001 - no connector row: llama-swap's default address
            cfg = {}
    llm_url = str((cfg or {}).get("base_url") or "").strip() or client.BASE_URL
    f = scheda.finestra(ed, now, origine)
    try:
        async with scheda.turno_voce(http, redis, mesh=mesh, llm_url=llm_url, entro=f.turno_entro,
                                     clock=_orologio) as via:
            resto = f.voce_entro - _orologio()
            if resto <= 0:
                raise scheda.SchedaNonDisponibile("la scheda è arrivata troppo tardi per la voce B")
            audio = await smmesh.con_battito(voce.episodio(http, url, ed.codice, segmenti, seed=seed,
                                                           motore=scheda.MOTORE, timeout_s=resto))
            log.info("podcast %s: voice B on the card (%s)", ed.codice, via)
            return audio, None
    except (scheda.SchedaNonDisponibile, voce.VoceError) as e:
        log.warning("podcast %s: voice B not used, Kokoro (%s)", ed.codice, e)
        return None, str(e)[:300]
    except Exception as e:  # whatever breaks in the voice B, the episode goes out with Kokoro
        log.warning("podcast %s: voice B failed, Kokoro", ed.codice, exc_info=True)
        return None, f"voce B non riuscita ({type(e).__name__})"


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
    motore: str | None = None
    nota_b: str | None = None
    if voce_b if voce_b is not None else await voce_b_accesa(sm):
        audio, nota_b = await _voce_scheda(sm, redis, http, url, ed, now, origine, copione.as_json(), seed)
        motore = scheda.MOTORE if audio is not None else None
    try:
        if audio is None:
            audio = await voce.episodio(http, url, ed.codice, copione.as_json(), seed=seed)
            motore = "kokoro"
        if len(audio.mp3) > MAX_DOCUMENT_BYTES:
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
                        **({"voce": motore} if motore else {}), **({"voce_nota": nota_b} if nota_b else {})},
            durata_s=audio.durata_s if audio else None, segmenti_s=audio.segmenti_s if audio else None,
            audio=audio.mp3 if audio else None, audio_bytes=len(audio.mp3) if audio else None,
            errore=errore, origine=origine)
        s.add(row)
        await s.flush()
        if invia and (audio is not None or testo_se_muto) and (claim is None or await claim(s)):
            if audio is not None:
                out = await enqueue_audio(
                    s, source=SOURCE, category=CATEGORY, level="info", caption=_caption(copione.sommario),
                    filename=_file_name(ed, fatti.giorno), content=audio.mp3, title=copione.titolo,
                    performer=PERFORMER, duration_s=round(durata) if durata else None)
                row.stato = "inviato"
            else:
                out = await enqueue(s, source=SOURCE, category=CATEGORY, level="info",
                                    text=f"{NO_AUDIO}\n\n{copione.sommario}")
            row.outbox_id = out.id
        rid = row.id
        stato = row.stato
    log.info("podcast %s %s: episode %s %s (%.0f s)", ed.codice, fatti.giorno, rid, stato, durata or 0)
    return Esito(rid, stato, durata, errore, copione)
