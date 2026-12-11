"""What the «banco di prova» reads from our database, read-only, frozen by `fino_a`: the newest news titles, the
daily closes, `newsllm.valuta` on its fixed sample (taken once, the same for every model), the gold news read as
the job reads them (the catalog for the symbol check) and their saved cards. The caller rolls the session back."""

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.newsllm import settings
from smtrading.newsllm import valuta as newsllm_valuta
from smtrading.newsllm.models import NewsClassification
from smtrading.storico.dati import text_max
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

    async def leggi_notizia(self, src: Any, voce: dict[str, Any]) -> newsllm_valuta.Reading:
        """A gold news item read with the current prompt on the file's title, provider tags and summary (cut as the
        job cuts it): `newsllm.valuta.read_one`, the symbol verified against our catalog."""
        news = SimpleNamespace(id=voce["news_id"], title=voce["titolo"], symbols=list(voce.get("etichette_fonte") or []))
        testo = voce.get("sommario")
        return await newsllm_valuta.read_one(self.session, src, news,  # type: ignore[arg-type]
                                             testo=testo[:text_max()] if testo else None, testo_dato=True)

    async def schede_salvate(self, ids: list[int]) -> dict[int, dict[str, Any]]:
        if not ids:
            return {}
        rows = (await self.session.execute(select(NewsClassification).where(
            NewsClassification.news_id.in_(ids), NewsClassification.corrente.is_(True),
            NewsClassification.esito == "ok"))).scalars().all()
        return {c.news_id: {"simbolo": c.simbolo, "tipo": c.tipo, "direzione": c.direzione,
                            "importanza": c.importanza, "grave": bool(c.grave_modello)} for c in rows}
