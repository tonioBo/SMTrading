"""«Schermo TV»: three more screens (`markets` «Mercati di oggi», `orders` «Ordini ed
esecuzioni», `campaign_chart` «Andamento della campagna») allowed in
`tv_displays.screen`, and `tv_displays.rotation_screens` (JSONB, null = every screen the
user may see): the screens the rotation goes through.

Downgrade: a selection on a new screen goes back to «campaign», the rotation's own list is
dropped (every screen rotates again), the old check comes back.

Revision ID: 0053
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None

OLD = "screen in ('flow','campaign','health')"
NEW = "screen in ('flow','campaign','health','markets','orders','campaign_chart')"


def upgrade() -> None:
    op.drop_constraint("ck_tv_displays_screen", "tv_displays", type_="check")
    op.create_check_constraint("ck_tv_displays_screen", "tv_displays", NEW)
    op.add_column("tv_displays", sa.Column("rotation_screens", JSONB(), nullable=True))


def downgrade() -> None:
    op.execute("update tv_displays set screen = 'campaign' "
               "where screen not in ('flow','campaign','health')")
    op.drop_column("tv_displays", "rotation_screens")
    op.drop_constraint("ck_tv_displays_screen", "tv_displays", type_="check")
    op.create_check_constraint("ck_tv_displays_screen", "tv_displays", OLD)
