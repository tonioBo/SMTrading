"""«Schermo TV»: the «Sperimentatore» screen (`lab`) allowed in `tv_displays.screen`.

Downgrade: a selection on it goes back to «campaign», `lab` leaves the stored rotation
lists, the old check comes back.

Revision ID: 0067
"""
from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None

OLD = "screen in ('flow','campaign','health','markets','orders','campaign_chart')"
NEW = "screen in ('flow','campaign','health','markets','orders','campaign_chart','lab')"


def upgrade() -> None:
    op.drop_constraint("ck_tv_displays_screen", "tv_displays", type_="check")
    op.create_check_constraint("ck_tv_displays_screen", "tv_displays", NEW)


def downgrade() -> None:
    op.execute("update tv_displays set screen = 'campaign' where screen = 'lab'")
    op.execute("update tv_displays set rotation_screens = rotation_screens - 'lab' "
               "where rotation_screens ? 'lab'")
    op.execute("update tv_displays set rotation_screens = null "
               "where rotation_screens = '[]'::jsonb")
    op.drop_constraint("ck_tv_displays_screen", "tv_displays", type_="check")
    op.create_check_constraint("ck_tv_displays_screen", "tv_displays", OLD)
