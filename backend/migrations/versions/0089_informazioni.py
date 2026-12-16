"""Five pieces of information for the agents (owner approval 15-16/12/2026, usi 5-9 of the week): `info_banche` (Fed
and ECB documents and the local model's reading), `info_macro` (the high-importance releases of the economic
calendar against the consensus), `info_insider` (SEC Form 4 transactions, read by code), `info_legami` and
`info_legami_letture` (suppliers, customers and competitors named in the annual reports), `info_voci` (the news items
read as unconfirmed rumours). No switch row: the switches live in `newsllm.switches` (missing = off).

Downgrade: the tables dropped.

Revision ID: 0089
Revises: 0088 (0088_giri: the release branch rilascio-giri-info-1612 puts the «giri» tables first)
"""
import sqlalchemy as sa
from alembic import op

revision = "0089"
down_revision = "0088"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "info_banche",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("banca", sa.String(8), nullable=False),
        sa.Column("tipo", sa.String(16), nullable=False),
        sa.Column("titolo", sa.String(500), nullable=False),
        sa.Column("link", sa.String(1000), nullable=False),
        sa.Column("pubblicato_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trovato_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("esito", sa.String(8), nullable=True),
        sa.Column("tono", sa.String(8), nullable=True),
        sa.Column("decisione", sa.String(12), nullable=True),
        sa.Column("cosa_cambia", sa.String(600), nullable=True),
        sa.Column("novita", sa.String(400), nullable=True),
        sa.Column("tentativi", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("modello", sa.String(128), nullable=True),
        sa.Column("versione", sa.String(32), nullable=True),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("seconds", sa.Numeric(), nullable=True),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("link", name="uq_info_banche_link"),
        sa.CheckConstraint("banca in ('fed', 'bce')", name="ck_info_banche_banca"),
        sa.CheckConstraint("esito is null or esito in ('ok', 'errore')", name="ck_info_banche_esito"),
    )
    op.create_index("ix_info_banche_pubblicato", "info_banche", ["pubblicato_at"])
    op.create_table(
        "info_macro",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("chiave", sa.String(300), nullable=False),
        sa.Column("evento", sa.String(200), nullable=False),
        sa.Column("valuta", sa.String(8), nullable=False),
        sa.Column("ora", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consenso", sa.String(32), nullable=True),
        sa.Column("precedente", sa.String(32), nullable=True),
        sa.Column("esito", sa.String(12), nullable=False, server_default="in_attesa"),
        sa.Column("uscito", sa.String(32), nullable=True),
        sa.Column("uscito_testo", sa.String(64), nullable=True),
        sa.Column("rispetto_attese", sa.String(8), nullable=True),
        sa.Column("pressione_tassi", sa.String(8), nullable=True),
        sa.Column("lettura", sa.String(300), nullable=True),
        sa.Column("news_id", sa.BigInteger(), sa.ForeignKey("news_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("tentativi", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("modello", sa.String(128), nullable=True),
        sa.Column("versione", sa.String(32), nullable=True),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("seconds", sa.Numeric(), nullable=True),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("chiave", name="uq_info_macro_chiave"),
        sa.CheckConstraint("esito in ('in_attesa', 'ok', 'non_trovato', 'errore')", name="ck_info_macro_esito"),
    )
    op.create_index("ix_info_macro_ora", "info_macro", ["ora"])
    op.create_table(
        "info_insider",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("chiave", sa.String(120), nullable=False),
        sa.Column("simbolo", sa.String(32), nullable=False),
        sa.Column("persona", sa.String(200), nullable=False),
        sa.Column("ruolo", sa.String(200), nullable=True),
        sa.Column("data", sa.Date(), nullable=False),
        sa.Column("depositato", sa.Date(), nullable=True),
        sa.Column("codice", sa.String(4), nullable=False),
        sa.Column("acquisito", sa.Boolean(), nullable=True),
        sa.Column("azioni", sa.Numeric(), nullable=True),
        sa.Column("prezzo", sa.Numeric(), nullable=True),
        sa.Column("dopo", sa.Numeric(), nullable=True),
        sa.Column("piano_10b5_1", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("titolo_strumento", sa.String(200), nullable=True),
        sa.Column("link", sa.String(1000), nullable=False),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("chiave", name="uq_info_insider_chiave"),
    )
    op.create_index("ix_info_insider_simbolo_data", "info_insider", ["simbolo", "data"])
    op.create_table(
        "info_legami",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("simbolo", sa.String(32), nullable=False),
        sa.Column("relazione", sa.String(12), nullable=False),
        sa.Column("nome", sa.String(200), nullable=False),
        sa.Column("legato", sa.String(32), nullable=True),
        sa.Column("documento", sa.String(1000), nullable=False),
        sa.Column("data_documento", sa.Date(), nullable=True),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("simbolo", "relazione", "nome", name="uq_info_legami"),
        sa.CheckConstraint("relazione in ('fornitore', 'cliente', 'concorrente')", name="ck_info_legami_relazione"),
    )
    op.create_index("ix_info_legami_legato", "info_legami", ["legato"])
    op.create_table(
        "info_legami_letture",
        sa.Column("simbolo", sa.String(32), primary_key=True),
        sa.Column("documento", sa.String(1000), nullable=False),
        sa.Column("esito", sa.String(8), nullable=False),
        sa.Column("nomi", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("tentativi", sa.SmallInteger(), nullable=False, server_default="1"),
        sa.Column("modello", sa.String(128), nullable=True),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("seconds", sa.Numeric(), nullable=True),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "info_voci",
        sa.Column("news_id", sa.BigInteger(), sa.ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("esito", sa.String(8), nullable=False),
        sa.Column("non_confermata", sa.Boolean(), nullable=True),
        sa.Column("motivo", sa.String(300), nullable=True),
        sa.Column("modello", sa.String(128), nullable=True),
        sa.Column("versione", sa.String(32), nullable=True),
        sa.Column("errore", sa.String(300), nullable=True),
        sa.Column("seconds", sa.Numeric(), nullable=True),
        sa.Column("tentativi", sa.SmallInteger(), nullable=False, server_default="1"),
        sa.Column("letto_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("esito in ('ok', 'errore')", name="ck_info_voci_esito"),
    )


def downgrade() -> None:
    op.drop_table("info_voci")
    op.drop_table("info_legami_letture")
    op.drop_index("ix_info_legami_legato", table_name="info_legami")
    op.drop_table("info_legami")
    op.drop_index("ix_info_insider_simbolo_data", table_name="info_insider")
    op.drop_table("info_insider")
    op.drop_index("ix_info_macro_ora", table_name="info_macro")
    op.drop_table("info_macro")
    op.drop_index("ix_info_banche_pubblicato", table_name="info_banche")
    op.drop_table("info_banche")
