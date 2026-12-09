"""Migration 0073: `news_classifications` and the `local_llm` connector row, born off; 0074: `avviso_per`."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from smtrading.connectors.models import Connector
from smtrading.newsllm.models import NewsClassification
from smtrading.storico.dati_models import NewsRow


async def test_migration_creates_table_and_connector_off(db_session):
    head = await db_session.scalar(text("SELECT version_num FROM alembic_version"))
    assert head >= "0073"
    conn = await db_session.get(Connector, "local_llm")
    assert conn is not None and conn.enabled is False
    news = NewsRow(link_key="lk-mig", title_key="tk-mig", title="Tesla cut", provider="yahoo",
                   published_at=datetime(2026, 12, 8, 18, tzinfo=UTC))
    db_session.add(news)
    await db_session.flush()
    db_session.add(NewsClassification(news_id=news.id, version="v1", model="m", esito="ok", tipo="altro"))
    await db_session.flush()
    rows = (await db_session.scalars(select(NewsClassification).where(
        NewsClassification.news_id == news.id))).all()
    assert len(rows) == 1 and rows[0].grave_modello is False and rows[0].classified_at is not None
    db_session.add(NewsClassification(news_id=news.id, version="v1", model="m", esito="ok"))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_avviso_per_only_portafoglio_or_osservazione(db_session):
    news = NewsRow(link_key="lk-mig2", title_key="tk-mig2", title="Tesla cut", provider="yahoo",
                   published_at=datetime(2026, 12, 8, 18, tzinfo=UTC))
    db_session.add(news)
    await db_session.flush()
    ok = NewsClassification(news_id=news.id, version="v1", model="m", esito="ok", avviso="inviato",
                            avviso_per="osservazione")
    db_session.add(ok)
    await db_session.flush()
    assert ok.avviso_per == "osservazione"
    db_session.add(NewsClassification(news_id=news.id, version="v2", model="m", esito="ok", avviso_per="boh"))
    with pytest.raises(IntegrityError):
        await db_session.flush()
