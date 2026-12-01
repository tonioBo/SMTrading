"""Free data sources, phases 2 and 3 (spec 2026-12-01), data only: the connector rows of
alternative.me's Crypto Fear & Greed index (`feargreed`), FINRA Reg SHO short volume
(`finra`), Eurostat (`eurostat`), CFTC Commitments of Traders (`cftc`), GDELT (`gdelt`) and
the Cboe VIX history (`cboe`), on (the seed never touches existing rows). They are not
market-data providers: no priority row lists them.

Downgrade: the rows are deleted.

Revision ID: 0057
"""
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None

_NAMES = ("cboe", "cftc", "eurostat", "feargreed", "finra", "gdelt")


def upgrade() -> None:
    for name in _NAMES:
        op.execute(
            "INSERT INTO connectors (name, enabled, health_status) "
            f"VALUES ('{name}', true, 'unknown') ON CONFLICT (name) DO NOTHING"
        )


def downgrade() -> None:
    names = ", ".join(f"'{n}'" for n in _NAMES)
    op.execute(f"DELETE FROM connectors WHERE name IN ({names})")
