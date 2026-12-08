"""Nightly Sestante snapshot of the lab: what each answer can be recomputed and checked from (Sestante's ask, posta 22
of 08/12/2026). New nullable columns of `sestante_snapshots`:

- `versione` (JSONB): Sestante's own {strumento, codice, allenato_fino} of the answer;
- `http_status`: Sestante's refusal (4xx/5xx) on an error row;
- `bars_n`, `bars_sha256`: how many bars were sent and their fingerprint (`lab.snapshot.bars_fingerprint`);
- `storico_1d` (JSONB): {version, status} of the day's «storico 1d» file sent to Sestante (`storico_sends`).

Rows written before stay as they are (nulls). Downgrade: the columns dropped.

Revision ID: 0069
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sestante_snapshots", sa.Column("versione", postgresql.JSONB(), nullable=True))
    op.add_column("sestante_snapshots", sa.Column("http_status", sa.Integer(), nullable=True))
    op.add_column("sestante_snapshots", sa.Column("bars_n", sa.Integer(), nullable=True))
    op.add_column("sestante_snapshots", sa.Column("bars_sha256", sa.String(64), nullable=True))
    op.add_column("sestante_snapshots", sa.Column("storico_1d", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    for col in ("storico_1d", "bars_sha256", "bars_n", "http_status", "versione"):
        op.drop_column("sestante_snapshots", col)
