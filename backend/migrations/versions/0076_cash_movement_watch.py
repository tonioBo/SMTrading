"""Money moving on the real accounts (spec 2026-12-10-movimenti-soldi-conti-reali-design.md, Matteo's yes of 10/12):
`cash_movement_watch`, one row per real-money link watched by brokers.cash_movements (first run done, the eToro
cash baseline and pending gap, a read error already told).

Downgrade: the table dropped (the next run is a first run again: past activities are claimed in job_runs, so no
alert is repeated).

Revision ID: 0076
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0076"
down_revision = "0075"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cash_movement_watch",
        sa.Column("link_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("broker_links.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("seeded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("baseline_gap", sa.Numeric(38, 18), nullable=True),
        sa.Column("pending_gap", sa.Numeric(38, 18), nullable=True),
        sa.Column("error_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("cash_movement_watch")
