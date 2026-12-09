"""The news sentinel on the watch too (owner's request of 09/12): `news_classifications.avviso_per`, which case the
alert (or its summary line) was about: portafoglio (a title held on a real-money account) | osservazione (not held,
with an entry signal or an open entry order on a real-money portfolio). Null on the rows told before.

Downgrade: the column dropped.

Revision ID: 0074
"""
import sqlalchemy as sa
from alembic import op

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("news_classifications", sa.Column("avviso_per", sa.String(16), nullable=True))
    op.create_check_constraint("ck_news_classifications_avviso_per", "news_classifications",
                               "avviso_per is null or avviso_per in ('portafoglio', 'osservazione')")


def downgrade() -> None:
    op.drop_constraint("ck_news_classifications_avviso_per", "news_classifications", type_="check")
    op.drop_column("news_classifications", "avviso_per")
