"""«Umore di forum e social» (uso 9, spec 2026-12-11-umore-social-design.md): `social_posts` (one row per public post
and symbol: fingerprint, short excerpt, times and the local model's reading; never the author) and the connector rows
of the two social sources, born OFF (`social_bluesky`, `social_reddit`: they need the owner's credentials). The seed
never touches an existing row; not market-data providers: no priority row lists them.

NOTE: numbered after main's head of 11/12 (0078); other branches of the same day add migrations too: renumber at merge.

Downgrade: the table dropped and the connector rows deleted.

Revision ID: 0079
"""
import sqlalchemy as sa
from alembic import op

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "social_posts",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("fonte", sa.String(32), nullable=False),
        sa.Column("simbolo", sa.String(32), nullable=False),
        sa.Column("impronta", sa.String(64), nullable=False),
        sa.Column("estratto", sa.String(300), nullable=False),
        sa.Column("postato_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("esito", sa.String(8), nullable=True),
        sa.Column("tono", sa.SmallInteger(), nullable=True),
        sa.Column("argomento", sa.String(32), nullable=True),
        sa.Column("voce", sa.Boolean(), nullable=True),
        sa.Column("spam", sa.Boolean(), nullable=True),
        sa.Column("modello", sa.String(128), nullable=True),
        sa.Column("versione", sa.String(32), nullable=True),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("seconds", sa.Numeric(), nullable=True),
        sa.Column("valutato_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("fonte", "impronta", "simbolo", name="uq_social_posts_fonte_impronta_simbolo"),
        sa.CheckConstraint("esito is null or esito in ('ok', 'errore')", name="ck_social_posts_esito"),
        sa.CheckConstraint("tono is null or tono between -2 and 2", name="ck_social_posts_tono"),
    )
    op.create_index("ix_social_posts_simbolo_postato", "social_posts", ["simbolo", "postato_at"])
    op.create_index("ix_social_posts_da_leggere", "social_posts", ["letto_at"], postgresql_where=sa.text("esito is null"))
    op.execute("INSERT INTO connectors (name, enabled, health_status) VALUES ('social_bluesky', false, 'unknown'), "
               "('social_reddit', false, 'unknown') ON CONFLICT (name) DO NOTHING")


def downgrade() -> None:
    op.execute("DELETE FROM connectors WHERE name IN ('social_bluesky', 'social_reddit')")
    op.drop_index("ix_social_posts_da_leggere", table_name="social_posts")
    op.drop_index("ix_social_posts_simbolo_postato", table_name="social_posts")
    op.drop_table("social_posts")
