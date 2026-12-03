"""No limits on the number of operations, second step (owner decision of 03/12/2026): the R8.1
fuse of real orders (`risk_profiles.max_live_orders_per_hour`, from 0018, with its check
constraint) goes away, and the automatic rules' `max_open_positions` brake leaves the
portfolios' `auto_brakes` (the rule versions keep it as history; it is ignored).

Downgrade: the column is back with its old default (30 per hour); the brake key is not
restored (a missing key takes the default of the older code).

Revision ID: 0063
"""
import sqlalchemy as sa
from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_risk_profiles_max_live_orders_per_hour", "risk_profiles",
                       type_="check")
    op.drop_column("risk_profiles", "max_live_orders_per_hour")
    op.execute("UPDATE portfolios SET auto_brakes = auto_brakes - 'max_open_positions'")


def downgrade() -> None:
    op.add_column("risk_profiles", sa.Column(
        "max_live_orders_per_hour", sa.Integer(), nullable=False, server_default="30"))
    op.create_check_constraint("ck_risk_profiles_max_live_orders_per_hour", "risk_profiles",
                               "max_live_orders_per_hour BETWEEN 1 AND 1000")
