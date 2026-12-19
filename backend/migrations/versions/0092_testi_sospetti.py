"""`testi_sospetti` (owner 18/12/2026, idea 40): the texts from outside with possible instructions aimed at AI
agents, withheld from the agents' answers (`smtrading.protezione`). One row per headline (or text) fingerprint. No
switch row: `protezione_testi` lives in `newsllm.switches` (missing = on).

Downgrade: the table dropped (a record only: the patterns need no table).

Revision ID: 0092
Revises: 0091
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0092"
down_revision = "0091"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "testi_sospetti",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("impronta", sa.String(64), nullable=False),
        sa.Column("news_id", sa.BigInteger(), sa.ForeignKey("news_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("da", sa.String(8), nullable=False),
        sa.Column("motivi", postgresql.ARRAY(sa.String(32)), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("titolo", sa.String(1000), nullable=True),
        sa.Column("estratto", sa.Text(), nullable=True),
        sa.Column("fonte", sa.String(200), nullable=True),
        sa.Column("link", sa.String(2000), nullable=True),
        sa.Column("simboli", postgresql.ARRAY(sa.String(32)), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("pubblicata_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trovato_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("strumento", sa.String(64), nullable=True),
        sa.Column("volte", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("trattenuto_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("avvisato_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fonti", postgresql.ARRAY(sa.String(200)), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("bloccata_fino", sa.DateTime(timezone=True), nullable=True),
        sa.Column("liberato_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("liberato_da", sa.String(200), nullable=True),
        sa.UniqueConstraint("impronta", name="uq_testi_sospetti_impronta"),
        sa.CheckConstraint("da in ('schema', 'modello', 'entrambi')", name="ck_testi_sospetti_da"),
    )
    op.create_index("ix_testi_sospetti_trovato_at", "testi_sospetti", ["trovato_at"])


def downgrade() -> None:
    op.drop_index("ix_testi_sospetti_trovato_at", table_name="testi_sospetti")
    op.drop_table("testi_sospetti")
