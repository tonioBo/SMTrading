"""Money moving on the real accounts (spec 2026-12-10-movimenti-soldi-conti-reali-design.md, Matteo's yes of 10/12):
`cash_movement_watch`, one row per real-money link watched by brokers.cash_movements (first run done, the eToro
cash baseline and pending gap, a read error already told, the last read and its outcome), and `cash_movements`, one
row per movement seen (status, the journal that stands for it, the panel's resolution).

Downgrade: both tables dropped (the movements' list with them; the journals booked stay in the ledger).

Revision ID: 0076
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0076"
down_revision = "0075"
branch_labels = None
depends_on = None

STATUSES = ("registrato", "abbinato", "solo_avviso", "da_registrare", "ignorato")
CATEGORIES = ("versamento", "prelievo", "interessi", "dividendo", "non_spiegato")


def upgrade() -> None:
    op.create_table(
        "cash_movement_watch",
        sa.Column("link_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("broker_links.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("seeded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("baseline_gap", sa.Numeric(38, 18), nullable=True),
        sa.Column("pending_gap", sa.Numeric(38, 18), nullable=True),
        sa.Column("error_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_outcome", sa.String(200), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_table(
        "cash_movements",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("link_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("broker_links.id"), nullable=False),
        sa.Column("broker_id", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("journal_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("journals.id"), nullable=True),
        sa.Column("portfolio_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("portfolios.id"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("resolved_by", sa.String(128), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("link_id", "broker_id", name="uq_cash_movements_link_broker_id"),
        sa.CheckConstraint("status IN (" + ", ".join(f"'{s}'" for s in STATUSES) + ")",
                           name="ck_cash_movements_status"),
        sa.CheckConstraint("category IN (" + ", ".join(f"'{c}'" for c in CATEGORIES) + ")",
                           name="ck_cash_movements_category"),
    )
    op.create_index("ix_cash_movements_day", "cash_movements", ["day", "id"])
    op.create_index("uq_cash_movements_journal_id", "cash_movements", ["journal_id"], unique=True)


def downgrade() -> None:
    op.drop_table("cash_movements")
    op.drop_table("cash_movement_watch")
