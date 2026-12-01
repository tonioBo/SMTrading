"""Free data sources (spec 2026-12-01, phase 1), data only: the connector rows of
ForexFactory, SEC EDGAR, FRED and the ECB Data Portal, on (the seed never touches existing
rows). They are not market-data providers: no priority row lists them.

Downgrade: the rows are deleted.

Revision ID: 0056
"""
from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

_NAMES = ("ecb", "forexfactory", "fred", "sec_edgar")


def upgrade() -> None:
    for name in _NAMES:
        op.execute(
            "INSERT INTO connectors (name, enabled, health_status) "
            f"VALUES ('{name}', true, 'unknown') ON CONFLICT (name) DO NOTHING"
        )


def downgrade() -> None:
    op.execute("DELETE FROM connectors WHERE name IN ('ecb', 'forexfactory', 'fred', 'sec_edgar')")
