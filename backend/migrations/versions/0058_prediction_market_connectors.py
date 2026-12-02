"""Prediction markets for `get_predictions` (owner decision of 02/12/2026), data only: the
connector rows of Polymarket (`polymarket`, on: the owner accepted its terms and the Italian
block of the site, and switches it off on the «Connettori» page when he wants) and Kalshi
(`kalshi`, OFF: its terms reserve the API to its members' own trading and forbid AI use, so
it is switched on only by the owner's decision). The seed never touches existing rows; they
are not market-data providers: no priority row lists them.

Downgrade: the rows are deleted.

Revision ID: 0058
"""
from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None

_ROWS = (("kalshi", "false"), ("polymarket", "true"))


def upgrade() -> None:
    for name, enabled in _ROWS:
        op.execute(
            "INSERT INTO connectors (name, enabled, health_status) "
            f"VALUES ('{name}', {enabled}, 'unknown') ON CONFLICT (name) DO NOTHING"
        )


def downgrade() -> None:
    names = ", ".join(f"'{n}'" for n, _ in _ROWS)
    op.execute(f"DELETE FROM connectors WHERE name IN ({names})")
