"""Uso 6 «Comunicati societari e bilanci letti per intero» (spec 2026-12-11-documenti-societari-design):
`document_cards`, one card per official document read by the local model (read once: unique on fonte + chiave).
No connector row: SEC EDGAR is the existing `sec_edgar`, the model the existing `local_llm`; the switches live in
`app_settings` (`newsllm.switches`, off).

Downgrade: the table dropped (its cards with it).

Revision ID: 0081 (renumbered from 0079 on integrazione/usi-4-9: after 0080_social_posts)
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0081"
down_revision = "0080"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_cards",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("simbolo", sa.String(32), nullable=False),
        sa.Column("fonte", sa.String(32), nullable=False),
        sa.Column("chiave", sa.String(500), nullable=False),
        sa.Column("tipo", sa.String(16), nullable=False),
        sa.Column("voci", postgresql.JSONB(), nullable=True),
        sa.Column("titolo", sa.String(500), nullable=True),
        sa.Column("data", sa.Date(), nullable=False),
        sa.Column("link", sa.String(500), nullable=False),
        sa.Column("esito", sa.String(8), nullable=False),
        sa.Column("impatto", sa.String(16), nullable=True),
        sa.Column("scheda", postgresql.JSONB(), nullable=True),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("modello", sa.String(128), nullable=False),
        sa.Column("versione", sa.String(96), nullable=False),
        sa.Column("parti", sa.SmallInteger(), nullable=True),
        sa.Column("secondi", sa.Numeric(), nullable=True),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("fonte", "chiave", name="uq_document_cards_fonte_chiave"),
        sa.CheckConstraint("esito in ('ok', 'errore')", name="ck_document_cards_esito"),
        sa.CheckConstraint("impatto is null or impatto in ('positivo', 'negativo', 'neutro')",
                           name="ck_document_cards_impatto"),
    )
    op.create_index("ix_document_cards_simbolo_data", "document_cards", ["simbolo", "data"])
    op.create_index("ix_document_cards_letto_at", "document_cards", ["letto_at"])


def downgrade() -> None:
    op.drop_index("ix_document_cards_letto_at", table_name="document_cards")
    op.drop_index("ix_document_cards_simbolo_data", table_name="document_cards")
    op.drop_table("document_cards")
