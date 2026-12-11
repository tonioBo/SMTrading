"""«Ricerca notturna» (owner, 12/12): `ricerca_notti`, `ricerca_famiglie`, `ricerca_prove`, `ricerca_candidate` and
the sequence of the RIC-n refs (spec 2026-12-12-ricerca-notturna-design).

Downgrade: the tables and the sequence dropped (the nights' results with them; the hidden test portfolios stay).

Revision ID: 0084
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0084"
down_revision = "0083"
branch_labels = None
depends_on = None


def _ts(name: str, **kw) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **kw)


def upgrade() -> None:
    op.execute("CREATE SEQUENCE ricerca_candidate_seq")
    op.create_table(
        "ricerca_notti",
        sa.Column("notte", sa.Date(), primary_key=True),
        _ts("inizio", nullable=False, server_default=sa.func.now()),
        _ts("fine", nullable=True),
        sa.Column("stato", sa.String(16), nullable=False),
        *(sa.Column(c, sa.Integer(), nullable=False, server_default="0")
          for c in ("famiglie", "combinazioni", "candidate", "scartate", "secondi", "processi")),
        sa.Column("avvisi", JSONB(), nullable=False, server_default="[]"),
        sa.CheckConstraint("stato IN ('in_corso', 'completata', 'interrotta')", name="ck_ricerca_notti_stato"),
    )
    op.create_table(
        "ricerca_famiglie",
        sa.Column("chiave", sa.String(200), primary_key=True),
        sa.Column("tipo", sa.String(16), nullable=False),
        sa.Column("strategia", sa.String(64), nullable=False),
        sa.Column("nome", sa.String(300), nullable=False, server_default=""),
        sa.Column("ricetta", JSONB(), nullable=False),
        sa.Column("simboli", JSONB(), nullable=False),
        sa.Column("valuta", sa.String(16), nullable=False, server_default=""),
        sa.Column("portafoglio_id", UUID(as_uuid=True), nullable=True),
        sa.Column("genitore_ref", sa.String(64), nullable=True),
        sa.Column("prove_totali", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("somma_sharpe", sa.Float(), nullable=False, server_default="0"),
        sa.Column("somma_sharpe2", sa.Float(), nullable=False, server_default="0"),
        sa.Column("verdetto", sa.String(16), nullable=True),
        sa.Column("motivo", sa.Text(), nullable=True),
        _ts("verdetto_at", nullable=True),
        sa.Column("ultima_notte", sa.Date(), nullable=True),
        sa.Column("suggerita_da", sa.String(128), nullable=True),
        sa.Column("nota", sa.Text(), nullable=True),
        _ts("creata_at", nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("verdetto IS NULL OR verdetto IN ('non_funziona', 'candidata', 'insufficiente')",
                           name="ck_ricerca_famiglie_verdetto"),
    )
    op.create_table(
        "ricerca_prove",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("notte", sa.Date(), nullable=False),
        sa.Column("famiglia", sa.String(200),
                  sa.ForeignKey("ricerca_famiglie.chiave", ondelete="CASCADE"), nullable=False),
        sa.Column("passo", sa.String(8), nullable=False),
        sa.Column("params", JSONB(), nullable=False),
        sa.Column("metriche", JSONB(), nullable=False),
        _ts("creata_at", nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_ricerca_prove_notte", "ricerca_prove", ["notte"])
    op.create_index("ix_ricerca_prove_famiglia", "ricerca_prove", ["famiglia"])
    op.create_table(
        "ricerca_candidate",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("ref", sa.String(16), nullable=False, unique=True),
        sa.Column("famiglia", sa.String(200), sa.ForeignKey("ricerca_famiglie.chiave"), nullable=False),
        sa.Column("notte", sa.Date(), nullable=False),
        sa.Column("nome", sa.String(300), nullable=False),
        sa.Column("descrizione", sa.Text(), nullable=False),
        sa.Column("strategia", sa.String(64), nullable=False),
        sa.Column("params", JSONB(), nullable=False),
        sa.Column("simboli", JSONB(), nullable=False),
        sa.Column("valuta", sa.String(16), nullable=False),
        sa.Column("genitore_ref", sa.String(64), nullable=True),
        sa.Column("origine_id", UUID(as_uuid=True), nullable=True),
        sa.Column("metriche", JSONB(), nullable=False),
        sa.Column("controlli", JSONB(), nullable=False),
        sa.Column("dsr", sa.Float(), nullable=False),
        sa.Column("stato", sa.String(16), nullable=False),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("portafoglio_id", UUID(as_uuid=True), sa.ForeignKey("portfolios.id"), nullable=True),
        _ts("in_attesa_dal", nullable=False, server_default=sa.func.now()),
        *(_ts(c, nullable=True) for c in ("in_prova_dal", "proposta_at", "approvata_at", "reale_dal",
                                          "chiusa_at")),
        sa.Column("criteri", JSONB(), nullable=True),
        _ts("aggiornata_at", nullable=True),
        sa.CheckConstraint("stato IN ('in_attesa', 'in_prova', 'proposta', 'ritirata', 'scaduta')",
                           name="ck_ricerca_candidate_stato"),
    )
    op.create_index("ix_ricerca_candidate_stato", "ricerca_candidate", ["stato"])


def downgrade() -> None:
    op.drop_index("ix_ricerca_candidate_stato", table_name="ricerca_candidate")
    op.drop_table("ricerca_candidate")
    op.drop_index("ix_ricerca_prove_famiglia", table_name="ricerca_prove")
    op.drop_index("ix_ricerca_prove_notte", table_name="ricerca_prove")
    op.drop_table("ricerca_prove")
    op.drop_table("ricerca_famiglie")
    op.drop_table("ricerca_notti")
    op.execute("DROP SEQUENCE ricerca_candidate_seq")
