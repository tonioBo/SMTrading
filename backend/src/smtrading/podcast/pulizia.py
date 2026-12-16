"""D2 (Matteo 15/12): the audio of the podcast is kept KEEP_DAYS days. Older episodes lose their MP3 (`audio` and
`audio_bytes` set to NULL: the portal then shows no player); title, script, caption, duration and every other field
stay for ever. Run by the podcast job once per Rome night from PULIZIA_AT (`job.PodcastJob`); idempotent (a second
run finds nothing). The MP3 sent on Telegram is not kept by the outbox (`telegram.sender`: emptied once sent)."""

import logging
from datetime import datetime, time, timedelta

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.podcast.models import PodcastEpisode

log = logging.getLogger(__name__)

KEEP_DAYS = 30
PULIZIA_AT = time(3, 0)  # Rome: a quiet hour, after the evening episodes


async def svuota_audio(session: AsyncSession, now: datetime) -> int:
    """Empty the audio of the episodes created more than KEEP_DAYS before `now` (not committed); how many."""
    res = await session.execute(
        update(PodcastEpisode)
        .where(PodcastEpisode.created_at < now - timedelta(days=KEEP_DAYS), PodcastEpisode.audio.is_not(None))
        .values(audio=None, audio_bytes=None)
        .execution_options(synchronize_session=False))
    n = res.rowcount or 0
    if n:
        log.info("podcast: audio of %d episodes older than %d days emptied", n, KEEP_DAYS)
    return n
