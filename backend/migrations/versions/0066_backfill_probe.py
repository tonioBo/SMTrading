"""«Storico dei prezzi»: `price_backfill.probe_on`, the day from which a daily row done short of its target (the
provider's history ended there) is asked again for older bars (`storico.backfill`: a better feed, another provider).

Data: the daily rows done by a late start or an empty answer get their first probe now: today those ended by a
provider other than Yahoo (Alpaca's IEX night of 03/12, Yahoo skipped for its quota), in a week those ended by Yahoo
(usually the deepest: mostly the check of the stored series' seams).

Downgrade: the column dropped.

Revision ID: 0066
"""
import sqlalchemy as sa
from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("price_backfill", sa.Column("probe_on", sa.Date(), nullable=True))
    op.execute("""
        UPDATE price_backfill
        SET probe_on = CASE WHEN provider = 'yahoo' THEN CURRENT_DATE + 7 ELSE CURRENT_DATE END
        WHERE kind = '1d' AND status = 'done'
          AND (note LIKE 'storia del fornitore %' OR note LIKE 'fine della storia del fornitore%')
    """)


def downgrade() -> None:
    op.drop_column("price_backfill", "probe_on")
