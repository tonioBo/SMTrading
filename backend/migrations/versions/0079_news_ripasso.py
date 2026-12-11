"""News read again and enriched (spec 2026-12-10-notizie-ripasso-arricchito, owner 10/12):

- `news_classifications`: `riassunto` (Italian, ≤200 characters), `titoli` (JSONB [{simbolo, ruolo, direzione}], the
  verified titles involved, the principale first), `simboli` (their symbols, GIN: the agents find a news item by a
  secondary title), `titoli_scartati` (the model's titles that did not resolve: dropped and counted), `corrente`
  (the row the agents, the sentinel, the podcast and the GPU page read: the latest `ok` row of the news item; an
  error never replaces it). At most one current row per news item (partial unique index). Backfilled: the latest
  `ok` row of each news item.
- `news_testi`: the provider's text of a news item, from legal API fields only (Finnhub/Alpaca `summary`,
  Alpaca/Benzinga `content` when the connector's `news_content` is on), HTML stripped and cut.
- `avviso_per` also `indiretto`: a sentinel alert on a held title the news names as negatively hit (a secondary
  title), not the news item's principale.
- `news_fatti` / `news_fatto_membri`: the same fact told by several sources: one fact, its members, the number of
  sources and the first one.

Downgrade: the tables and columns dropped.

Revision ID: 0079
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None

BACKFILL_CURRENT = """
UPDATE news_classifications SET corrente = true WHERE id IN (
    SELECT DISTINCT ON (news_id) id FROM news_classifications WHERE esito = 'ok'
    ORDER BY news_id, classified_at DESC, id DESC)
"""


def upgrade() -> None:
    op.add_column("news_classifications", sa.Column("riassunto", sa.String(240), nullable=True))
    op.add_column("news_classifications", sa.Column("titoli", postgresql.JSONB(), nullable=True))
    op.add_column("news_classifications", sa.Column("simboli", postgresql.ARRAY(sa.String(32)), nullable=False,
                                                    server_default=sa.text("'{}'")))
    op.add_column("news_classifications", sa.Column("titoli_scartati", sa.SmallInteger(), nullable=True))
    op.add_column("news_classifications", sa.Column("corrente", sa.Boolean(), nullable=False,
                                                    server_default=sa.text("false")))
    op.execute(BACKFILL_CURRENT)
    op.drop_constraint("ck_news_classifications_avviso_per", "news_classifications", type_="check")
    op.create_check_constraint("ck_news_classifications_avviso_per", "news_classifications",
                               "avviso_per is null or avviso_per in ('portafoglio', 'osservazione', 'indiretto')")
    op.create_index("uq_news_classifications_corrente", "news_classifications", ["news_id"], unique=True,
                    postgresql_where=sa.text("corrente"))
    op.create_index("ix_news_classifications_simboli", "news_classifications", ["simboli"],
                    postgresql_using="gin")
    # the verified symbol of the current readings (the filters by symbol no longer go by version)
    op.create_index("ix_news_classifications_corrente_simbolo", "news_classifications", ["simbolo"],
                    postgresql_where=sa.text("corrente"))

    op.create_table(
        "news_testi",
        sa.Column("news_id", sa.BigInteger(), sa.ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("testo", sa.String(4000), nullable=False),
        sa.Column("fonte", sa.String(16), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("fonte in ('summary', 'content')", name="ck_news_testi_fonte"),
    )
    op.create_table(
        "news_fatti",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("simbolo", sa.String(32), nullable=True),
        sa.Column("primo_news_id", sa.BigInteger(), sa.ForeignKey("news_items.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("prima_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ultima_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("n_fonti", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "news_fatto_membri",
        sa.Column("news_id", sa.BigInteger(), sa.ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("fatto_id", sa.BigInteger(), sa.ForeignKey("news_fatti.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chiave", sa.String(64), nullable=False),
        sa.Column("simbolo", sa.String(32), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("come", sa.String(8), nullable=False),
        sa.CheckConstraint("come in ('primo', 'titolo', 'simili', 'modello')", name="ck_news_fatto_membri_come"),
    )
    op.create_index("ix_news_fatto_membri_fatto", "news_fatto_membri", ["fatto_id"])
    op.create_index("ix_news_fatto_membri_chiave", "news_fatto_membri", ["chiave", "published_at"])
    op.create_index("ix_news_fatto_membri_simbolo", "news_fatto_membri", ["simbolo", "published_at"])


def downgrade() -> None:
    op.drop_table("news_fatto_membri")
    op.drop_table("news_fatti")
    op.drop_table("news_testi")
    op.drop_constraint("ck_news_classifications_avviso_per", "news_classifications", type_="check")
    op.execute("UPDATE news_classifications SET avviso_per = 'portafoglio' WHERE avviso_per = 'indiretto'")
    op.create_check_constraint("ck_news_classifications_avviso_per", "news_classifications",
                               "avviso_per is null or avviso_per in ('portafoglio', 'osservazione')")
    op.drop_index("ix_news_classifications_corrente_simbolo", table_name="news_classifications")
    op.drop_index("ix_news_classifications_simboli", table_name="news_classifications")
    op.drop_index("uq_news_classifications_corrente", table_name="news_classifications")
    for col in ("corrente", "titoli_scartati", "simboli", "titoli", "riassunto"):
        op.drop_column("news_classifications", col)
