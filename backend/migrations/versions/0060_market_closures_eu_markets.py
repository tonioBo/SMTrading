"""«Catalogo più grande» (owner decision of 02/12/2026): the manual closures accept the new European markets
(Amsterdam, Brussels, Lisbon, Dublin, Madrid, SIX, Stockholm, Copenhagen, Helsinki, Oslo, Vienna).

Downgrade: older code has no such markets (market_status would raise NOT_FOUND): their closures are dropped,
their instruments deactivated (as 0012 did for EURONEXT_PARIS), and the constraint of 0024 is back.

Revision ID: 0060
"""
from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None

# the calendar markets of instruments.market_hours.CALENDARS at this revision
_MARKETS = (
    "'NASDAQ', 'NYSE', 'MTA', 'XETRA', 'EURONEXT_PARIS', 'EURONEXT_AMSTERDAM', 'EURONEXT_BRUSSELS', "
    "'EURONEXT_LISBON', 'EURONEXT_DUBLIN', 'MADRID', 'SIX', 'STOCKHOLM', 'COPENHAGEN', 'HELSINKI', 'OSLO', "
    "'VIENNA', 'LSE'"
)
_MARKETS_0024 = "'NASDAQ', 'NYSE', 'MTA', 'XETRA', 'EURONEXT_PARIS', 'LSE'"
_NEW = (
    "'EURONEXT_AMSTERDAM', 'EURONEXT_BRUSSELS', 'EURONEXT_LISBON', 'EURONEXT_DUBLIN', 'MADRID', 'SIX', "
    "'STOCKHOLM', 'COPENHAGEN', 'HELSINKI', 'OSLO', 'VIENNA'"
)


def upgrade() -> None:
    op.drop_constraint("ck_market_closures_market", "market_closures", type_="check")
    op.create_check_constraint("ck_market_closures_market", "market_closures", f"market in ({_MARKETS})")


def downgrade() -> None:
    op.execute(f"DELETE FROM market_closures WHERE market IN ({_NEW})")
    op.execute(f"UPDATE instruments SET active = false WHERE market IN ({_NEW})")
    op.drop_constraint("ck_market_closures_market", "market_closures", type_="check")
    op.create_check_constraint("ck_market_closures_market", "market_closures", f"market in ({_MARKETS_0024})")
