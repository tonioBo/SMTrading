"""«Storico dei dati» (owner decision of 04/12/2026): the news, macro series, sentiment, prediction-market quotes and
calendar events SMTrading reads, kept in its own database (`smtrading.storico.dati_models`), plus the state of the
macro series' backfill. `storico_sends.tipo` widens to the new kinds of the «storico» send to Sestante (each off by
default: the setting `neurograph_storico` keeps its kinds).

Downgrade: the new tables dropped; the sends of the new kinds deleted, the old check and width restored.

Revision ID: 0064
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None

_OLD_TIPI = "tipo in ('1d', '1m', 'prezzi')"
_NEW_TIPI = "tipo in ('1d', '1m', 'prezzi', 'notizie', 'macro', 'sentimento', 'previsioni', 'eventi')"


def _times() -> list[sa.Column]:
    return [sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())]


def upgrade() -> None:
    op.create_table(
        "news_items",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("link_key", sa.String(64), nullable=False),
        sa.Column("title_key", sa.String(64), nullable=False),
        sa.Column("title", sa.String(1000), nullable=False),
        sa.Column("link", sa.String(2000), nullable=True),
        sa.Column("source", sa.String(200), nullable=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("language", sa.String(32), nullable=True),
        sa.Column("country", sa.String(64), nullable=True),
        sa.Column("symbols", postgresql.ARRAY(sa.String(32)), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("tone", sa.Numeric(), nullable=True),
        sa.UniqueConstraint("link_key", name="uq_news_items_link_key"),
        sa.UniqueConstraint("title_key", name="uq_news_items_title_key"),
    )
    op.create_index("ix_news_items_published_at", "news_items", ["published_at"])
    op.create_index("ix_news_items_first_seen_at", "news_items", ["first_seen_at"])
    op.create_index("ix_news_items_symbols", "news_items", ["symbols"], postgresql_using="gin")
    op.execute("CREATE INDEX ix_news_items_title_fts ON news_items USING gin (to_tsvector('simple', title))")

    op.create_table(
        "macro_observations",
        sa.Column("source", sa.String(16), primary_key=True),
        sa.Column("series", sa.String(32), primary_key=True),
        sa.Column("obs_date", sa.Date(), primary_key=True),
        sa.Column("period", sa.String(16), nullable=False),
        sa.Column("value", sa.Numeric(), nullable=False),
        sa.Column("unit", sa.String(16), nullable=True),
        sa.Column("frequency", sa.String(16), nullable=True),
        *_times(),
    )
    op.create_index("ix_macro_observations_series", "macro_observations", ["series", "obs_date"])
    op.create_index("ix_macro_observations_updated_at", "macro_observations", ["updated_at"])

    op.create_table(
        "sentiment_points",
        sa.Column("source", sa.String(16), primary_key=True),
        sa.Column("series", sa.String(48), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("value", sa.Numeric(), nullable=False),
        sa.Column("label", sa.String(64), nullable=True),
        sa.Column("data", postgresql.JSONB(), nullable=True),
        *_times(),
    )
    op.create_index("ix_sentiment_points_updated_at", "sentiment_points", ["updated_at"])

    op.create_table(
        "prediction_quotes",
        sa.Column("source", sa.String(16), primary_key=True),
        sa.Column("market_key", sa.String(64), primary_key=True),
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("topic", sa.String(16), nullable=False),
        sa.Column("question", sa.String(500), nullable=False),
        sa.Column("event", sa.String(500), nullable=True),
        sa.Column("outcome", sa.String(100), nullable=True),
        sa.Column("probability_pct", sa.Numeric(), nullable=False),
        sa.Column("price_basis", sa.String(8), nullable=True),
        sa.Column("volume_24h", sa.BigInteger(), nullable=True),
        sa.Column("volume_unit", sa.String(8), nullable=True),
        sa.Column("close_date", sa.Date(), nullable=True),
        sa.Column("url", sa.String(500), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_prediction_quotes_hour", "prediction_quotes", ["hour"])
    op.create_index("ix_prediction_quotes_topic_hour", "prediction_quotes", ["topic", "hour"])

    op.create_table(
        "calendar_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("event_key", sa.String(64), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("currency", sa.String(8), nullable=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("importance", sa.String(16), nullable=True),
        sa.Column("actual", sa.String(64), nullable=True),
        sa.Column("forecast", sa.String(64), nullable=True),
        sa.Column("previous", sa.String(64), nullable=True),
        sa.Column("form", sa.String(16), nullable=True),
        sa.Column("link", sa.String(500), nullable=True),
        sa.Column("data", postgresql.JSONB(), nullable=True),
        *_times(),
        sa.UniqueConstraint("event_key", name="uq_calendar_events_event_key"),
        sa.CheckConstraint("kind in ('macro', 'earnings', 'filing')", name="ck_calendar_events_kind"),
    )
    op.create_index("ix_calendar_events_event_date", "calendar_events", ["event_date"])
    op.create_index("ix_calendar_events_symbol", "calendar_events", ["symbol", "event_date"])
    op.create_index("ix_calendar_events_updated_at", "calendar_events", ["updated_at"])

    op.create_table(
        "macro_backfill",
        sa.Column("source", sa.String(16), primary_key=True),
        sa.Column("item", sa.String(48), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("rows", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("note", sa.String(300), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status in ('pending', 'done', 'error')", name="ck_macro_backfill_status"),
    )

    op.drop_constraint("ck_storico_sends_tipo", "storico_sends", type_="check")
    op.alter_column("storico_sends", "tipo", type_=sa.String(16), existing_type=sa.String(8), existing_nullable=False)
    op.create_check_constraint("ck_storico_sends_tipo", "storico_sends", _NEW_TIPI)


def downgrade() -> None:
    op.execute("DELETE FROM storico_sends WHERE tipo NOT IN ('1d', '1m', 'prezzi')")
    op.drop_constraint("ck_storico_sends_tipo", "storico_sends", type_="check")
    op.alter_column("storico_sends", "tipo", type_=sa.String(8), existing_type=sa.String(16), existing_nullable=False)
    op.create_check_constraint("ck_storico_sends_tipo", "storico_sends", _OLD_TIPI)
    for table in ("macro_backfill", "calendar_events", "prediction_quotes", "sentiment_points", "macro_observations",
                  "news_items"):
        op.drop_table(table)
