"""E10, «riepilogo serale notizie gravi» (owner 13/12): one silent Telegram message in the evening with the grave news
of importance 3 (the model's highest) on titles that no real-money portfolio holds or watches, for the owner's
information only.

- When: from AT (Rome) until CUTOFF, once a day (job_runs `newsllm.sera` per Rome date, claimed in the transaction of
  its outbox row: a restart never sends twice); a day whose evening passed with the worker down is not recovered.
- What: the current readings (`corrente`, esito ok) published in the last WINDOW, importanza 3, `rules.final_grave`,
  a verified principale (`simbolo`), never told by the sentinel (`avviso` null), whose principale is neither held on
  a real-money portfolio (an open position, `real_money_portfolio_ids`) nor in watch there (`alerts._watch`: entry
  signal in the cached signals, resting entry order). The same fact told by several sources (`newsllm.fatti`) once:
  its newest reading. Newest first, the Italian riassunto (else the headline).
- Nothing at all when empty. Category CATEGORY: always sent silent (`telegram.outbox.sent_silent`).
- The switch `notizie_sera` («Elaborazioni GPU», on by default): it reads the database only, the model is never
  called, so it works with the model switched off too. The sentinel's alerts on our titles do not change."""

import logging
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.jobs.runs import run_job_once
from smtrading.newsllm import rules
from smtrading.newsllm.alerts import FOOTER, SUMMARY_MAX, SUMMARY_TITLE_MAX, _watch
from smtrading.newsllm.models import NewsClassification, NewsFactMember
from smtrading.portfolios.models import real_money_portfolio_ids
from smtrading.positions.models import Position
from smtrading.storico.dati_models import NewsRow
from smtrading.telegram.outbox import SILENT_CATEGORY, enqueue
from smtrading.telegram.render import utf16_len

log = logging.getLogger(__name__)

SWITCH = "notizie_sera"
JOB = "newsllm.sera"
CATEGORY = SILENT_CATEGORY
SOURCE = "system:gpu"
ROME = ZoneInfo("Europe/Rome")
AT, CUTOFF = time(22, 15), time(23, 30)
WINDOW = timedelta(hours=24)
NOTE = "Titoli né in portafoglio né in osservazione sui conti reali: per conoscenza."


async def _ours(session: AsyncSession) -> set[str]:
    return set(await session.scalars(
        select(Position.symbol).where(Position.qty != 0, Position.portfolio_id.in_(real_money_portfolio_ids()))))


async def build(session: AsyncSession, redis: Any, now: datetime) -> str | None:
    """The evening message, or None when there is nothing to tell."""
    rows = (await session.execute(
        select(NewsClassification, NewsRow, NewsFactMember.fatto_id)
        .join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .outerjoin(NewsFactMember, NewsFactMember.news_id == NewsClassification.news_id)
        .where(NewsClassification.corrente.is_(True), NewsClassification.esito == "ok",
               NewsClassification.importanza == 3, NewsClassification.simbolo.is_not(None),
               NewsClassification.avviso.is_(None),
               NewsRow.published_at > now - WINDOW, NewsRow.published_at <= now)
        .order_by(NewsRow.published_at.desc(), NewsClassification.id.desc()))).all()
    rows = [(c, n, f) for c, n, f in rows
            if rules.final_grave(n.title, grave_modello=c.grave_modello, grave_regola=c.grave_regola)]
    if not rows:
        return None
    ours = await _ours(session)
    watched = await _watch(session, redis, {c.simbolo for c, _, _ in rows} - ours)
    seen: set[str] = set()
    items: list[tuple[str, str]] = []
    for c, n, fatto in rows:
        if c.simbolo in ours or watched.get(c.simbolo):
            continue
        key = f"f{fatto}" if fatto is not None else f"n{n.id}"
        if key in seen:
            continue
        seen.add(key)
        items.append((c.simbolo, " ".join((c.riassunto or n.title or "").split())[:SUMMARY_TITLE_MAX]))
    if not items:
        return None
    lines = [f"🗞 Notizie gravi di oggi su titoli che non abbiamo ({len(items)})"]
    size = utf16_len(lines[0])
    for i, (sym, what) in enumerate(items):
        line = f"• {sym}: {what}"
        if size + utf16_len(line) + 1 > SUMMARY_MAX - 200:
            lines.append(f"… e altre {len(items) - i}.")
            break
        lines.append(line)
        size += utf16_len(line) + 1
    lines += [NOTE, FOOTER]
    return "\n".join(lines)


async def send(session: AsyncSession, redis: Any, now: datetime, *, on: bool) -> bool:
    """Queues the evening message when due (switch on, AT <= Rome time < CUTOFF, not done today); True when a
    message was queued. The caller commits (the claim and the row together)."""
    local = now.astimezone(ROME)
    if not on or not (AT <= local.time() < CUTOFF):
        return False
    if not await run_job_once(session, JOB, local.date().isoformat()):
        return False
    text = await build(session, redis, now)
    if text is None:
        log.info("evening news: nothing grave on titles not ours today")
        return False
    await enqueue(session, source=SOURCE, category=CATEGORY, level="info", text=text)
    return True


__all__ = ["AT", "CATEGORY", "CUTOFF", "JOB", "SWITCH", "build", "send"]
