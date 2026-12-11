"""What the «banco di prova» reads from our database, read-only, frozen by `fino_a`: the newest news titles, the
daily closes, and `newsllm.valuta` on its fixed sample (taken once, the same for every model). The caller rolls the
session back."""

from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.newsllm import settings
from smtrading.newsllm import valuta as newsllm_valuta
from smtrading.storico.dati_models import NewsRow
from smtrading.storico.models import Bar1d

GRAVI = 50  # older grave news added to the sample, as `newsllm-valuta --gravi`


class DbFonte:
    def __init__(self, session: AsyncSession):
        self.session = session
        self._campione: list[Any] | None = None

    async def notizie(self, fino_a: datetime, n: int) -> list[dict[str, Any]]:
        rows = (await self.session.execute(
            select(NewsRow.title, NewsRow.symbols, NewsRow.language).where(NewsRow.published_at < fino_a)
            .order_by(NewsRow.published_at.desc(), NewsRow.id.desc()).limit(n))).all()
        return [{"titolo": t, "simboli": list(s or []), "lingua": lang} for t, s, lang in rows]

    async def barre(self, simbolo: str, fino_a: datetime, giorni: int) -> list[float]:
        rows = (await self.session.execute(
            select(Bar1d.close).where(Bar1d.symbol == simbolo, Bar1d.day < fino_a.date())
            .order_by(Bar1d.day.desc()).limit(giorni))).scalars().all()
        return [float(x) for x in reversed(rows)]

    async def notizie_classificate(self, http: httpx.AsyncClient, modello: str, n: int,
                                   fino_a: datetime) -> dict[str, Any]:
        if self._campione is None:
            version = await settings.current_version(self.session)
            self._campione = await newsllm_valuta.sample(self.session, version, fino_a, n, GRAVI)
        report = await newsllm_valuta.evaluate(self.session, http, modello, n=n, gravi=GRAVI,
                                               fino_a=fino_a, rows=self._campione)
        return report.as_dict()
