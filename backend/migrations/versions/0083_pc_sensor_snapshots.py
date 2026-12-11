"""«Sensori del PC» (Matteo 11/12): `pc_sensor_snapshots`, one row per reading of the Windows host's hardware sensors
(LibreHardwareMonitor, every 5 minutes, kept 7 days by the job).

Downgrade: the table dropped (the 7 days of readings with it).

Revision ID: 0083
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0083"
down_revision = "0082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pc_sensor_snapshots",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("sensori", JSONB(), nullable=True),
        sa.Column("valori", JSONB(), nullable=True),
    )
    op.create_index("ix_pc_sensor_snapshots_letto_at", "pc_sensor_snapshots", ["letto_at"])


def downgrade() -> None:
    op.drop_index("ix_pc_sensor_snapshots_letto_at", table_name="pc_sensor_snapshots")
    op.drop_table("pc_sensor_snapshots")
