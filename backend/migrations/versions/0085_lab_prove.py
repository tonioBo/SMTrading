"""Laboratorio, one hidden portfolio per strategy in trial (owner, 12/12): `lab_prove` links a LAB-n in trial to its
hidden 4.000 EUR portfolio run by SMTrading on the nightly signals (spec 2026-12-12-lab-portafogli-per-strategia).

Downgrade: the table dropped (the trial portfolios stay, as hidden portfolios).

Revision ID: 0085
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0085"
down_revision = "0084"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lab_prove",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ref", sa.String(16), nullable=False),
        sa.Column("portfolio_id", UUID(as_uuid=True), sa.ForeignKey("portfolios.id", ondelete="CASCADE"),
                  nullable=False, unique=True),
        sa.Column("stato_dal", sa.DateTime(timezone=True), nullable=False),
        sa.Column("iniziata_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finita_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("archiviata_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_lab_prove_ref", "lab_prove", ["ref"])
    op.create_index("ux_lab_prove_aperta", "lab_prove", ["ref"], unique=True,
                    postgresql_where=sa.text("finita_at IS NULL"))


def downgrade() -> None:
    op.drop_index("ux_lab_prove_aperta", table_name="lab_prove")
    op.drop_index("ix_lab_prove_ref", table_name="lab_prove")
    op.drop_table("lab_prove")
