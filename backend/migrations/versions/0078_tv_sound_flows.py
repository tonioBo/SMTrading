"""The TV's flow sounds (Matteo 10/12, «mi aspetto suoni anche nei flussi ad ogni flusso»): `tv_displays.sound_flows`,
the Flow screen's soft tick for each flow, under the same sounds switch and quiet hours; on by default (it plays only
when the sounds are on).

Downgrade: the column dropped.

Revision ID: 0078
"""
import sqlalchemy as sa
from alembic import op

revision = "0078"
down_revision = "0077"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tv_displays", sa.Column("sound_flows", sa.Boolean(), nullable=False,
                                           server_default=sa.text("true")))


def downgrade() -> None:
    op.drop_column("tv_displays", "sound_flows")
