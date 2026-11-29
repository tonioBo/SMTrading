"""«Gemelli senza agenti»: `portfolios.twin_of_id`, the original a twin portfolio copies
(a hidden simulated portfolio outside the totals that runs the CEO-approved strategies of
its original with the backtester's rules, `smtrading.twins`). At most one twin per
original among the portfolios that are not archived.

Downgrade: the twins stop being exported to Neurograph (`neurograph_export` false: they
would otherwise be sent as «prova_intraday»), then the index and the column are dropped;
the twin portfolios themselves stay, as plain portfolios outside the totals.

Revision ID: 0054
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("portfolios", sa.Column(
        "twin_of_id", UUID(as_uuid=True),
        sa.ForeignKey("portfolios.id", name="fk_portfolios_twin_of_id"), nullable=True))
    op.create_index("uq_portfolios_twin_of_live", "portfolios", ["twin_of_id"], unique=True,
                    postgresql_where=sa.text("status <> 'archived' AND twin_of_id IS NOT NULL"))


def downgrade() -> None:
    op.execute(sa.text(
        "UPDATE portfolios SET neurograph_export = false WHERE twin_of_id IS NOT NULL"))
    op.drop_index("uq_portfolios_twin_of_live", table_name="portfolios")
    op.drop_constraint("fk_portfolios_twin_of_id", "portfolios", type_="foreignkey")
    op.drop_column("portfolios", "twin_of_id")
