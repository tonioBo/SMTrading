"""The Telegram outbox: rows are written in the caller's transaction and sent by the
worker's OutboxSender.

`source`: "agent:<uuid>" for an agent's message, "system:<origin>" for SMTrading's own, the origin being the
«Fiume dei flussi» node that sends it (ORIGINS): `sorv` the monitoring jobs (sentinel, alarms, goal alerts,
summaries, backups, Paperclip watchdog, Sestante sends), `sync` the broker side, `eng` messages about an order
(the activity feed's fills and orders, protections, the day and plan closes), `rules` the automatic rules, `wake`
the day wake without an agent, `portal` a portal action, `gpu` the local model's jobs (news sentinel, podcast, prima dei
conti, umore), `ricerca` the «Ricerca notturna»'s morning report; `lab` (the Laboratorio's nights) is drawn from its
cage `gabbia` (ORIGIN_ALIASES). A plain "system" (older rows) is read as `sorv`."""

import uuid
from datetime import timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.telegram.config import TelegramConfig, load_config
from smtrading.telegram.models import OutboxStatus, TelegramOutbox
from smtrading.telegram.render import MAX_LEN, utf16_len

AGENT_WINDOW_S = 60
STALE_AFTER = timedelta(hours=24)  # R7.1: older non-critical news is not sent any more
STALE_MESSAGE = "Non inviato: in pausa da più di 24 ore"
LIVE_CATEGORY = "live"  # real-money messages: never stale-skipped (Ruling R8.4)
# real-money messages that ring in the quiet hours too (owner decisions: 08/12 the daily loss limit of a real
# portfolio; 09/12 the news sentinel's alerts, held or in watch — its summary stays silent; 10/12 money moving on a
# real account, brokers.cash_movements); every other message is sent silent at night
LOUD_LIVE_HEADS = ("🔴 REALE · perdita giornaliera", "📌 IN PORTAFOGLIO", "👀 IN OSSERVAZIONE",
                   "💶 MOVIMENTO DI SOLDI")
# always sent silent, by day too (E10, owner 13/12: the evening grave news on titles not ours, `newsllm.serale`)
SILENT_CATEGORY = "notizie_sera"
MAX_DOCUMENT_BYTES = 20 * 1024 * 1024  # a document row: at most 20 MB
CAPTION_MAX_LEN = 1024  # Telegram's limit of a caption, in UTF-16 units
DOCUMENT_NAME_MAX = 128
SYSTEM = "system"
ORIGINS = ("sorv", "sync", "eng", "rules", "wake", "portal", "gpu", "ricerca")
ORIGIN_ALIASES = {"lab": "gabbia"}  # a source's tag -> the flow node that sends it


def loud_at_night(row: TelegramOutbox) -> bool:
    """True for the real-money messages sent with sound in the quiet hours too."""
    return row.category == LIVE_CATEGORY and (row.text or "").startswith(LOUD_LIVE_HEADS)


def sent_silent(row: TelegramOutbox, *, quiet: bool) -> bool:
    """The message goes without sound: a SILENT_CATEGORY one always, the others in the quiet hours (`quiet`) unless
    loud at night."""
    return row.category == SILENT_CATEGORY or (quiet and not loud_at_night(row))


def is_system(source: str | None) -> bool:
    return source == SYSTEM or (source or "").startswith(SYSTEM + ":")


def system_origin(source: str | None) -> str:
    """The flow node of a system message (`sorv` when unknown or untagged)."""
    origin = (source or "").removeprefix(SYSTEM + ":")
    origin = ORIGIN_ALIASES.get(origin, origin)
    return origin if origin in ORIGINS or origin in ORIGIN_ALIASES.values() else "sorv"


async def enqueue(session: AsyncSession, *, source: str, category: str, level: str,
                  text: str, entities: list | None = None,
                  cfg: TelegramConfig | None = None) -> TelegramOutbox:
    """`paused` while the configuration is paused, `pending` otherwise. Over-long texts are
    the caller's bug (split them first with `split_message`); the length is measured in
    UTF-16 units, never less than the character count Telegram allows. `cfg`: the
    configuration already loaded in this transaction (saves a decrypt per message)."""
    if utf16_len(text) > MAX_LEN:
        raise ValueError(f"telegram text longer than {MAX_LEN} UTF-16 units")
    if cfg is None:
        cfg = await load_config(session)
    row = TelegramOutbox(
        source=source, category=category, level=level, text=text, entities=entities or None,
        status=OutboxStatus.paused if cfg.paused else OutboxStatus.pending,
    )
    session.add(row)
    await session.flush()
    return row


async def enqueue_document(session: AsyncSession, *, source: str, category: str, level: str,
                           caption: str, filename: str, content: bytes,
                           entities: list | None = None,
                           cfg: TelegramConfig | None = None) -> TelegramOutbox:
    """A document row (sent with sendDocument, `caption` stored as its text), `paused` or
    `pending` as `enqueue`. The file is stored in the row until it is sent or skipped.
    A file over MAX_DOCUMENT_BYTES, an empty one, a caption over CAPTION_MAX_LEN or a
    bad name is the caller's bug (ValueError)."""
    if not content or len(content) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"telegram document must be 1 byte to {MAX_DOCUMENT_BYTES} bytes")
    if utf16_len(caption) > CAPTION_MAX_LEN:
        raise ValueError(f"telegram caption longer than {CAPTION_MAX_LEN} UTF-16 units")
    if not filename or len(filename) > DOCUMENT_NAME_MAX or "/" in filename:
        raise ValueError("telegram document name not valid")
    if cfg is None:
        cfg = await load_config(session)
    row = TelegramOutbox(
        source=source, category=category, level=level, text=caption,
        entities=entities or None, document=content, document_name=filename,
        status=OutboxStatus.paused if cfg.paused else OutboxStatus.pending,
    )
    session.add(row)
    await session.flush()
    return row


AUDIO_TITLE_MAX = 64


async def enqueue_audio(session: AsyncSession, *, source: str, category: str, level: str,
                        caption: str, filename: str, content: bytes, title: str, performer: str,
                        duration_s: int | None = None, cfg: TelegramConfig | None = None) -> TelegramOutbox:
    """An MP3 sent as an audio track (sendAudio: Telegram's player, with `title` and `performer`): a document row
    (`enqueue_document`'s rules and limits) with `document_meta` {kind: audio, title, performer, duration}."""
    if not title or len(title) > AUDIO_TITLE_MAX or not performer or len(performer) > AUDIO_TITLE_MAX:
        raise ValueError("telegram audio title or performer not valid")
    row = await enqueue_document(session, source=source, category=category, level=level, caption=caption,
                                 filename=filename, content=content, cfg=cfg)
    row.document_meta = {"kind": "audio", "title": title, "performer": performer,
                         "duration": int(duration_s) if duration_s else None}
    await session.flush()
    return row


async def agent_sent_last_minute(session: AsyncSession, agent_id: uuid.UUID) -> int:
    """Messages the agent queued in the last 60 s. Takes a per-agent transaction lock first,
    so concurrent `send_telegram` calls of one agent count and insert one after the other."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                          {"k": f"tg:{agent_id}"})
    return await session.scalar(
        select(func.count()).select_from(TelegramOutbox).where(
            TelegramOutbox.source == f"agent:{agent_id}",
            TelegramOutbox.created_at > func.now() - text(f"interval '{AGENT_WINDOW_S} seconds'"),
        )
    ) or 0


async def resume_paused(session: AsyncSession) -> int:
    """The paused rows go back to pending, due now. The non-critical ones created more than
    STALE_AFTER ago are `skipped` instead (the planner's rule for old news); critical and
    real-money (category `live`) rows are always sent. Returns the rows resumed."""
    await session.execute(
        update(TelegramOutbox)
        .where(TelegramOutbox.status == OutboxStatus.paused,
               TelegramOutbox.level != "critical",
               TelegramOutbox.category != LIVE_CATEGORY,
               TelegramOutbox.created_at < func.now() - STALE_AFTER)
        .values(status=OutboxStatus.skipped, last_error=STALE_MESSAGE, document=None)
    )
    result = await session.execute(
        update(TelegramOutbox)
        .where(TelegramOutbox.status == OutboxStatus.paused)
        .values(status=OutboxStatus.pending, next_attempt_at=func.now())
    )
    return result.rowcount or 0


async def retry_outbox(session: AsyncSession, outbox_id: int) -> TelegramOutbox:
    row = await session.get(TelegramOutbox, outbox_id, with_for_update=True)
    if row is None:
        raise SMTError(ErrorCode.NOT_FOUND, "messaggio non trovato", {"field": "id"})
    if row.status != OutboxStatus.failed:
        raise SMTError(ErrorCode.INVALID_ORDER, "si possono riprovare solo i messaggi non inviati",
                       {"field": "status"})
    row.status = OutboxStatus.pending
    row.attempts = 0
    row.last_error = None
    row.next_attempt_at = await session.scalar(select(func.now()))
    await session.flush()
    return row
