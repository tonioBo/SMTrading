"""Uso n. 8 of the 16 GB card, «conference call sui risultati trascritte e riassunte» (spec
2026-12-11-conference-call-design.md): `conference_calls`, one row per call from the request to the summary card,
the transcript kept for uso n. 7. Everything is off after deploy (switch `conference_call`, model not chosen).

NOTE: numbered 0079 on branch feat/uso8-conference-call; renumber at merge (sibling branches use the same number).

Downgrade: the table dropped (transcripts and cards with it).

Revision ID: 0079
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conference_calls",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("periodo", sa.String(16), nullable=True),
        sa.Column("data_call", sa.Date(), nullable=True),
        sa.Column("fonte", sa.String(16), nullable=False),
        sa.Column("ingresso", sa.String(16), nullable=False),
        sa.Column("origine_url", sa.String(2000), nullable=True),
        sa.Column("chiave", sa.String(64), nullable=False),
        sa.Column("stato", sa.String(16), nullable=False, server_default=sa.text("'in_coda'")),
        sa.Column("tentativi", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("trascrizione", sa.Text(), nullable=True),
        sa.Column("trascrizione_da", sa.String(8), nullable=True),
        sa.Column("modello_asr", sa.String(128), nullable=True),
        sa.Column("modello_llm", sa.String(128), nullable=True),
        sa.Column("scheda", JSONB(), nullable=True),
        sa.Column("richiesta_da", sa.String(200), nullable=True),
        sa.Column("creata_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("aggiornata_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("trascritta_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("riassunta_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("chiave", name="uq_conference_calls_chiave"),
        sa.CheckConstraint("fonte in ('manuale', 'agente', 'sec_edgar')", name="ck_conference_calls_fonte"),
        sa.CheckConstraint("ingresso in ('audio', 'file', 'testo', 'testo_url')", name="ck_conference_calls_ingresso"),
        sa.CheckConstraint("stato in ('in_coda', 'pronta', 'errore')", name="ck_conference_calls_stato"),
    )
    op.create_index("ix_conference_calls_symbol_creata", "conference_calls", ["symbol", "creata_at"])
    op.create_index("ix_conference_calls_stato", "conference_calls", ["stato"])


def downgrade() -> None:
    op.drop_index("ix_conference_calls_stato", table_name="conference_calls")
    op.drop_index("ix_conference_calls_symbol_creata", table_name="conference_calls")
    op.drop_table("conference_calls")
