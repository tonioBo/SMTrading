"""«Notizie lette da un modello locale» (spec 2026-12-08-notizie-modello-locale-design.md, owner's yes of 08/12):
`news_classifications` (one row per news item and version of the local model's reading) and the connector row of
the local model (`local_llm`, OFF: switched on from the page «Elaborazioni GPU»). The seed never touches an existing
row; it is not a market-data provider: no priority row lists it.

Downgrade: the table dropped (its classifications with it) and the connector row deleted.

Revision ID: 0073
"""
import sqlalchemy as sa
from alembic import op

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_classifications",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("news_id", sa.BigInteger(), sa.ForeignKey("news_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.String(96), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("esito", sa.String(8), nullable=False),
        sa.Column("simbolo_modello", sa.String(32), nullable=True),
        sa.Column("simbolo", sa.String(32), nullable=True),
        sa.Column("tipo", sa.String(32), nullable=True),
        sa.Column("direzione", sa.String(16), nullable=True),
        sa.Column("importanza", sa.SmallInteger(), nullable=True),
        sa.Column("grave_modello", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("grave_regola", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("motivo", sa.String(200), nullable=True),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("seconds", sa.Numeric(), nullable=True),
        sa.Column("classified_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("avviso", sa.String(16), nullable=True),
        sa.Column("avvisato_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("news_id", "version", name="uq_news_classifications_news_version"),
        sa.CheckConstraint("esito in ('ok', 'errore')", name="ck_news_classifications_esito"),
        sa.CheckConstraint("avviso is null or avviso in ('inviato', 'in_riepilogo', 'riepilogato')",
                           name="ck_news_classifications_avviso"),
    )
    op.create_index("ix_news_classifications_classified_at", "news_classifications", ["classified_at"])
    op.create_index("ix_news_classifications_version_simbolo", "news_classifications", ["version", "simbolo"])
    op.execute("INSERT INTO connectors (name, enabled, health_status) VALUES ('local_llm', false, 'unknown') "
               "ON CONFLICT (name) DO NOTHING")


def downgrade() -> None:
    op.execute("DELETE FROM connectors WHERE name = 'local_llm'")
    op.drop_index("ix_news_classifications_version_simbolo", table_name="news_classifications")
    op.drop_index("ix_news_classifications_classified_at", table_name="news_classifications")
    op.drop_table("news_classifications")
