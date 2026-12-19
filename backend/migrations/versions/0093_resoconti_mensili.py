"""`resoconti_mensili` (idea 21, 19/12/2026): the monthly PDF report, one row per month and kind (closed or still
running). No switch row: `resoconto_mensile` lives in `newsllm.switches` (missing = off).

Downgrade: the table dropped, its PDFs with it (they can be prepared again from the portal's data).

Revision ID: 0093
Revises: 0092
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0093"
down_revision = "0092"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "resoconti_mensili",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("mese", sa.Date(), nullable=False),
        sa.Column("parziale", sa.Boolean(), nullable=False),
        sa.Column("fino_al", sa.Date(), nullable=False),
        sa.Column("origine", sa.String(16), nullable=False),
        sa.Column("sintesi", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("commento", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("pdf", sa.LargeBinary(), nullable=False),
        sa.Column("pdf_bytes", sa.BigInteger(), nullable=False),
        sa.Column("creato_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("mese", "parziale", name="uq_resoconti_mensili_mese"),
        sa.CheckConstraint("extract(day from mese) = 1", name="ck_resoconti_mensili_mese"),
        sa.CheckConstraint("origine in ('programma', 'richiesta')", name="ck_resoconti_mensili_origine"),
    )


def downgrade() -> None:
    op.drop_table("resoconti_mensili")
