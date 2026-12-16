"""The GPU's bus (SMMesh, D2, owner's approval of 16/12; guide smbus/docs/smtrading.md): the connector row `smmesh`,
OFF. Off (or without the project's key, pasted by the owner on «Connettori»), the local model goes to llama-swap and
the regista exactly as before. The seed never touches an existing row; not a market-data provider: no priority row.

Downgrade: the connector row deleted (its encrypted settings with it).

Revision ID: 0090
Revises: 0089
"""
from alembic import op

revision = "0090"
down_revision = "0089"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("INSERT INTO connectors (name, enabled, health_status) VALUES ('smmesh', false, 'unknown') "
               "ON CONFLICT (name) DO NOTHING")


def downgrade() -> None:
    op.execute("DELETE FROM connectors WHERE name = 'smmesh'")
