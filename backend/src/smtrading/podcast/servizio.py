"""One episode of the podcast, end to end: the facts (`fatti`), the local model's narration (`narrazione`, optional),
the script (`copione`), the audio (`voce` service), the row in `podcast_episodes` and, when asked, the Telegram audio
(`enqueue_audio`, source `system:gpu`, category `daily`: an ordinary message, silent only in the quiet hours that
both editions avoid).

When the voice service fails the episode row says why (stato errore) and, when it had to be sent, the written
caption goes out as a plain message with a line saying the audio is missing: the evening is never silent.

`claim`: called in the sending transaction before anything is queued; False = already sent by someone else
(job_runs), nothing is queued and the row stays «pronto»."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.newsllm import adesso
from smtrading.podcast import voce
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


@adesso.seguito  # the panel «Adesso» of «Elaborazioni GPU»: the episode in preparation and its phase
async def genera(sm: async_sessionmaker[AsyncSession], redis: Any, qs: Any, http: httpx.AsyncClient,
                 ed: Edizione, now: datetime, *, invia: bool, origine: str, claim: Claim | None = None,
                 voce_url: str | None = None, usa_modello: bool = True, testo_se_muto: bool = True) -> Esito:
    """`testo_se_muto` False: without audio nothing is claimed nor queued (the job retries later)."""
    fatti = await Raccoglitore(sm, redis, qs).raccogli(ed, now)
    await adesso.avanza(redis, "podcast", fase="testo")
    narrazione = await narra(sm, redis, fatti) if usa_modello else {}
    copione = componi(fatti, narrazione)
    audio: voce.Audio | None = None
    errore: str | None = None
    await adesso.avanza(redis, "podcast", fase="voce")
    try:
        audio = await voce.episodio(http, voce_url or get_settings().voce_url, ed.codice, copione.as_json(),
                                    seed=int(fatti.giorno.strftime("%Y%m%d")))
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
                        "frasi_modello": sum(1 for x in narrazione.get("notizie") or [] if x)},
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
