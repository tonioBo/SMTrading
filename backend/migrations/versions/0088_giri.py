"""«Giri semplici» (E19, owner 15-16/12/2026): `giri`, the register of the Risk Manager's and the
Portfolio Manager's controlled runs, one row per scheduled fire, with the outcome (started,
skipped, ...) and its reasons (`smtrading.giri.models`).

Downgrade: the table dropped (the register with it).

Revision ID: 0088
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0088"
down_revision = "0087"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "giri",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("routine_id", sa.String(64), nullable=False),
        sa.Column("routine", sa.String(128), nullable=False),
        sa.Column("agente", sa.String(64), nullable=False),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("fire_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deciso_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("esito", sa.String(16), nullable=False),
        sa.Column("perche", sa.String(32), nullable=True),
        sa.Column("motivi", postgresql.JSONB(), nullable=False),
        sa.Column("controlli", postgresql.JSONB(), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=True),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("tentativi", sa.BigInteger(), server_default="0", nullable=False),
        sa.UniqueConstraint("routine_id", "fire_at", name="uq_giri_routine_fire"),
    )
    op.create_index("ix_giri_fire_at", "giri", ["fire_at"])


def downgrade() -> None:
    op.drop_index("ix_giri_fire_at", table_name="giri")
    op.drop_table("giri")
