"""Money moving on the real accounts, point 5 of the spec (Matteo's yes of 10/12, «gli agenti se ne accorgono da
soli»): on each `cash_movements` row the agents' event (`activity_id`), the account's value in EUR before and after
the movement, and the CEO's Paperclip issue (`ceo_status`, the issue's id and identifier, the last error, the
attempts, whether the failure was told).

Downgrade: the columns dropped (the events in the activity feed and the issues in Paperclip stay).

Revision ID: 0077
"""
import sqlalchemy as sa
from alembic import op

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None

CEO_STATUSES = ("da_avvisare", "avvisato", "spento", "non_inviato")


def upgrade() -> None:
    op.add_column("cash_movements", sa.Column("activity_id", sa.BigInteger(), nullable=True))
    op.add_column("cash_movements", sa.Column("value_before_eur", sa.Numeric(38, 18), nullable=True))
    op.add_column("cash_movements", sa.Column("value_after_eur", sa.Numeric(38, 18), nullable=True))
    op.add_column("cash_movements", sa.Column("ceo_status", sa.String(16), nullable=True))
    op.add_column("cash_movements", sa.Column("ceo_issue_id", sa.String(64), nullable=True))
    op.add_column("cash_movements", sa.Column("ceo_issue_identifier", sa.String(64), nullable=True))
    op.add_column("cash_movements", sa.Column("ceo_error", sa.String(200), nullable=True))
    op.add_column("cash_movements", sa.Column("ceo_attempts", sa.SmallInteger(), nullable=False,
                                              server_default=sa.text("0")))
    op.add_column("cash_movements", sa.Column("ceo_failure_told", sa.Boolean(), nullable=False,
                                              server_default=sa.text("false")))
    op.create_check_constraint(
        "ck_cash_movements_ceo_status", "cash_movements",
        "ceo_status IS NULL OR ceo_status IN (" + ", ".join(f"'{s}'" for s in CEO_STATUSES) + ")")
    op.create_index("ix_cash_movements_ceo_due", "cash_movements", ["id"],
                    postgresql_where=sa.text("ceo_status = 'da_avvisare'"))


def downgrade() -> None:
    op.drop_index("ix_cash_movements_ceo_due", table_name="cash_movements")
    op.drop_constraint("ck_cash_movements_ceo_status", "cash_movements", type_="check")
    for col in ("ceo_failure_told", "ceo_attempts", "ceo_error", "ceo_issue_identifier", "ceo_issue_id",
                "ceo_status", "value_after_eur", "value_before_eur", "activity_id"):
        op.drop_column("cash_movements", col)
