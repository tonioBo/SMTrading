"""Tables of the nightly snapshot for the lab (migration 0068): Yahoo fundamentals, Sestante answers, the 300 of a month."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from smtrading.lab.snapshot_models import FundamentalsSnapshot, SestanteSnapshot, SnapshotSet

NOW = datetime(2026, 12, 8, 23, 50, tzinfo=UTC)


async def _upsert_twice(session, model, row: dict, keys: list[str], change: dict) -> int:
    for values in (row, {**row, **change}):
        stmt = insert(model).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=keys, set_={k: stmt.excluded[k] for k in values if k not in keys})
        await session.execute(stmt)
    return await session.scalar(select(func.count()).select_from(model))


async def test_tables_exist_and_upsert_by_key(db_session):
    n = await _upsert_twice(db_session, FundamentalsSnapshot, {
        "day": date(2026, 12, 8), "symbol": "AAPL", "provider": "yahoo", "collected_at": NOW,
        "market_cap": Decimal("3.5e12"), "pe": Decimal("31.2"), "eps": None, "dividend_yield": None,
        "high_52w": None, "low_52w": None, "currency": "USD", "extra": {"beta": 1.2},
    }, ["day", "symbol"], {"pe": Decimal(32)})
    assert n == 1
    assert await db_session.scalar(select(FundamentalsSnapshot.pe)) == Decimal(32)

    n = await _upsert_twice(db_session, SestanteSnapshot, {
        "day": date(2026, 12, 8), "symbol": "AAPL", "tool": "forecast", "asked_at": NOW,
        "answered_at": NOW, "status": "ok", "message": None, "answer": {"p_up": 0.55},
    }, ["day", "symbol", "tool"], {"status": "errore", "message": "503", "answered_at": None})
    assert n == 1

    n = await _upsert_twice(db_session, SnapshotSet, {
        "month": "2026-12", "symbol": "AAPL", "rank": 1, "dollar_volume": Decimal("1e10"),
    }, ["month", "symbol"], {"rank": 2})
    assert n == 1


async def test_sestante_row_keeps_versione_fingerprint_and_storico(db_session):
    db_session.add(SestanteSnapshot(
        day=date(2026, 12, 8), symbol="AAPL", tool="trend", asked_at=NOW, answered_at=NOW, status="ok",
        answer={"above_200d": True}, versione={"strumento": "tendenza", "codice": "c1", "allenato_fino": None},
        bars_n=500, bars_sha256="a" * 64, storico_1d={"version": 1, "status": "confirmed"}))
    db_session.add(SestanteSnapshot(day=date(2026, 12, 8), symbol="AAPL", tool="regime", asked_at=NOW,
                                    status="errore", message="Sestante did not answer", http_status=503))
    await db_session.flush()
    rows = {r.tool: r for r in (await db_session.execute(select(SestanteSnapshot))).scalars()}
    assert rows["trend"].versione["codice"] == "c1" and rows["trend"].bars_sha256 == "a" * 64
    assert rows["trend"].storico_1d == {"version": 1, "status": "confirmed"} and rows["regime"].http_status == 503


async def test_sestante_status_is_checked(db_session):
    db_session.add(SestanteSnapshot(day=date(2026, 12, 8), symbol="MSFT", tool="regime", asked_at=NOW,
                                    status="boh"))
    with pytest.raises(IntegrityError, match="ck_sestante_snapshots_status"):
        await db_session.flush()


def test_migration_chain_is_single_after_the_tv_lab_screen():
    """0068 follows 0067 («Schermo TV»: the «Sperimentatore» screen, merged first): one head only."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from conftest import BACKEND_DIR

    script = ScriptDirectory.from_config(Config(str(BACKEND_DIR / "alembic.ini")))
    assert script.get_heads() == ["0086"]  # 0079 news re-pass, 0080 social posts, 0081 document cards, 0082 calls,
    # 0083 the PC sensors, 0084 the Ricerca notturna, 0085 the Laboratorio's trial portfolios, 0086 the owner's yes
    assert script.get_revision("0086").down_revision == "0085"
    assert script.get_revision("0085").down_revision == "0084"
    assert script.get_revision("0084").down_revision == "0083"
    assert script.get_revision("0068").down_revision == "0067"
    assert script.get_revision("0068").path.endswith("0068_lab_snapshots.py")
    assert script.get_revision("0069").down_revision == "0068"  # Sestante's versione and the bars' fingerprint
