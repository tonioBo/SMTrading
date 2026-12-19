"""The worker job «protezione dei testi» (behind the startup gate): a pass every CHECK_S, no model, no call outside.

1. The news items stored since the last pass (id order, at most PER_STEP; the first pass starts RECENT ago: never the
   archive) are checked by `schemi`, headline and body text (`news_testi`, which most tools do not show but the
   classification reads): a suspicious one is written in `testi_sospetti`, and from then on withheld everywhere
   (for `registro.BLOCCO`). So are the body texts that come later, for a news already read.
2. Once a day, from AT (Rome) to CUTOFF, one silent Telegram message for the texts not told yet, all together:
   how many, source, symbols and reason; never the raw text (a chat is read by agents too). Nothing new: no message.

The switch `protezione_testi` off: nothing. State (`STATE_KEY`): {ultimo_id, at, testi_da, testi}: the newest body
text read and the news of those read in its last MARGINE (a slow transaction may show an older one later)."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.jobs.runs import run_job_once
from smtrading.newsllm.models import NewsText
from smtrading.newsllm.settings import _get, _put
from smtrading.protezione import registro, schemi
from smtrading.protezione.guardia import coperto, impronta
from smtrading.protezione.models import TestoSospetto
from smtrading.storico.dati_models import NewsRow
from smtrading.telegram.outbox import SILENT_CATEGORY, enqueue
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

CHECK_S = 60
PER_STEP = 500
RECENT = timedelta(hours=48)
MARGINE = timedelta(minutes=10)
STATE_KEY = "protezione.stato"
JOB = "protezione.avviso"
SOURCE = "system:sorv"
ROME = ZoneInfo("Europe/Rome")
AT, CUTOFF = time(19, 0), time(22, 0)
MAX_RIGHE = 10


class ProtezioneJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S) -> None:
        self._sm = sessionmaker
        self._clock = clock
        self._check_s = check_s

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.warning("protezione dei testi: tick failed", exc_info=True)
            await job_tick()
            await asyncio.sleep(self._check_s)

    async def tick(self) -> dict[str, int] | None:
        now = self._clock()
        async with self._sm() as s:
            if not await registro.acceso(s):
                return None
            out = await self._controlla(s, now)
            await s.commit()
        async with self._sm() as s:
            await self._avvisa(s, now)
            await s.commit()
        return out

    @staticmethod
    async def _controlla(s: AsyncSession, now: datetime) -> dict[str, int]:
        state = await _get(s, STATE_KEY)
        state = state if isinstance(state, dict) else {}
        last = state.get("ultimo_id")
        q = select(NewsRow, NewsText.testo, NewsText.created_at).outerjoin(NewsText, NewsText.news_id == NewsRow.id)
        new = q.where(NewsRow.id > last) if isinstance(last, int) else q.where(NewsRow.first_seen_at >= now - RECENT)
        rows = list((await s.execute(new.order_by(NewsRow.id).limit(PER_STEP))).all())
        # the texts added later to a news already read
        letti = {int(k): datetime.fromisoformat(v) for k, v in (state.get("testi") or {}).items()}
        if isinstance(last, int):
            da = datetime.fromisoformat(state["testi_da"]) if state.get("testi_da") else now - RECENT
            rows += (await s.execute(q.where(
                NewsRow.id <= last, NewsText.created_at > da - MARGINE, NewsRow.id.not_in(list(letti)))
                .order_by(NewsText.created_at, NewsRow.id).limit(PER_STEP))).all()
        noto = await registro.leggi(s, {impronta(n.title) for n, _, _ in rows}, now=now)
        sospette = 0
        for news, testo, _ in rows:
            liberato = noto.liberati.get(impronta(news.title))
            trovati = {t: m for t in (news.title, testo)
                       if t and (m := schemi.controlla(t)) and not coperto(t, liberato)}
            if trovati:
                sospette += 1
                await registro.segna(s, news, {m for v in trovati.values() for m in v}, da="schema",
                                     estratto="\n".join(trovati), now=now)
        if rows:
            letti |= {n.id: at for n, _, at in rows if at is not None}
            fino = max(letti.values(), default=None)
            await _put(s, STATE_KEY, {
                "ultimo_id": max([n.id for n, _, _ in rows] + [last or 0]), "at": now.astimezone(UTC).isoformat(),
                "testi_da": fino.isoformat() if fino else state.get("testi_da"),
                "testi": {str(k): v.isoformat() for k, v in letti.items() if fino and v > fino - MARGINE}})
        return {"lette": len(rows), "sospette": sospette}

    @staticmethod
    async def _avvisa(s: AsyncSession, now: datetime) -> bool:
        local = now.astimezone(ROME)
        if not AT <= local.time() < CUTOFF:
            return False
        rows = list(await s.scalars(select(TestoSospetto).where(
            TestoSospetto.avvisato_at.is_(None), TestoSospetto.liberato_at.is_(None)).order_by(TestoSospetto.id)))
        if not rows or not await run_job_once(s, JOB, local.date().isoformat()):
            return False
        await enqueue(s, source=SOURCE, category=SILENT_CATEGORY, level="info", text=messaggio(rows))
        await s.execute(update(TestoSospetto).where(TestoSospetto.id.in_([r.id for r in rows]))
                        .values(avvisato_at=now))
        return True


def messaggio(rows: list[Any]) -> str:
    n = len(rows)
    lines = [f"🛡 {n} testi con possibili istruzioni nascoste" if n > 1 else "🛡 1 testo con possibili istruzioni nascoste",
             ("Gli agenti non li hanno letti: vedono solo che esistono." if all(r.da != "modello" for r in rows) else
              "Quelli trovati dalle regole sono nascosti agli agenti.")]
    for r in rows[:MAX_RIGHE]:
        fonte = schemi.leggibile(r.fonte)[:60] if r.fonte and not schemi.controlla(r.fonte) else "fonte non indicata"
        perche = ", ".join(schemi.MOTIVI.get(m, m) for m in r.motivi or []) or "segnalato"
        lines.append(f"• {fonte}{' · ' + ', '.join(r.simboli[:4]) if r.simboli else ''}: {perche}"
                     f"{' (solo segnalata dal modello: gli agenti la leggono)' if r.da == 'modello' else ''}")
    if n > MAX_RIGHE:
        lines.append(f"… e altri {n - MAX_RIGHE}.")
    lines.append("Il testo è nella pagina Mercati, scheda Notizie, «Testi trattenuti».")
    return "\n".join(lines)
