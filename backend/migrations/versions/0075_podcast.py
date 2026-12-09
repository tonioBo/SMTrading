"""The daily audio podcast (spec 2026-12-09-podcast-design.md, owner's yes of 09/12): `podcast_episodes` (one row per
generated episode: script, caption, MP3, duration, outcome) and `telegram_outbox.document_meta` (a document row sent
as an audio track: {kind: audio, title, performer, duration}; null: a plain document).

Downgrade: the table dropped (its episodes with it) and the column dropped.

Revision ID: 0075
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "podcast_episodes",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("edizione", sa.String(8), nullable=False),
        sa.Column("giorno", sa.Date(), nullable=False),
        sa.Column("stato", sa.String(16), nullable=False),
        sa.Column("titolo", sa.String(200), nullable=False),
        sa.Column("copione", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("sommario", sa.Text(), nullable=False, server_default=""),
        sa.Column("narrazione", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("durata_s", sa.Numeric(), nullable=True),
        sa.Column("segmenti_s", postgresql.JSONB(), nullable=True),
        sa.Column("audio", sa.LargeBinary(), nullable=True),
        sa.Column("audio_bytes", sa.BigInteger(), nullable=True),
        sa.Column("errore", sa.String(500), nullable=True),
        sa.Column("origine", sa.String(16), nullable=False),
        sa.Column("outbox_id", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("stato in ('pronto', 'inviato', 'errore')", name="ck_podcast_episodes_stato"),
        sa.CheckConstraint("edizione in ('ita', 'usa')", name="ck_podcast_episodes_edizione"),
    )
    op.create_index("ix_podcast_episodes_created_at", "podcast_episodes", ["created_at"])
    op.add_column("telegram_outbox", sa.Column("document_meta", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("telegram_outbox", "document_meta")
    op.drop_index("ix_podcast_episodes_created_at", table_name="podcast_episodes")
    op.drop_table("podcast_episodes")
