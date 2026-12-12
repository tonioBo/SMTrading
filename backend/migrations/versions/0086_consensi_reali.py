"""The owner's yes for real money (owner decision 12/12/2026 23:20): `consensi_reali`, one row per request of a
Ricerca notturna (RIC-n) or Laboratorio (LAB-n) strategy to trade on the real accounts, with his answer and the
maximum amount he wrote with the yes.
`ricerca_candidate.reale_dal` stays, no longer read nor written.

Downgrade: the table dropped (the answers with it).

Revision ID: 0086
"""
import sqlalchemy as sa
from alembic import op

revision = "0086"
down_revision = "0085"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "consensi_reali",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("ref", sa.String(16), nullable=False),
        sa.Column("ciclo_dal", sa.DateTime(timezone=True), nullable=False),
        sa.Column("chiesto_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("si_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("si_da", sa.String(320), nullable=True),
        sa.Column("importo_eur", sa.Numeric(14, 2), nullable=True),
        sa.Column("importo_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("importo_da", sa.String(320), nullable=True),
        sa.Column("no_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("no_da", sa.String(320), nullable=True),
        sa.UniqueConstraint("ref", "ciclo_dal", name="uq_consensi_reali_ref_ciclo"),
        sa.CheckConstraint("importo_eur > 0", name="ck_consensi_reali_importo"),
        sa.CheckConstraint("si_at IS NULL OR importo_eur IS NOT NULL", name="ck_consensi_reali_si_importo"),
    )


def downgrade() -> None:
    op.drop_table("consensi_reali")
