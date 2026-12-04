"""Moves the rows sitting in the default partitions of the price bars (`bars_1m_default`: minutes older than the
window of `partitions.wanted`, `bars_1d_default`: days before FIRST_YEAR_1D) into partitions of their own: months for
`bars_1m`, years for `bars_1d`. A partition cannot be created while the default one holds rows of its range, so:

1. plan (always, read only): the months/years found in the default partition, their rows, the partitions missing;
2. detach (one short transaction, `lock_timeout`): the default partition is detached and renamed `<table>_default_old`,
   an empty default partition and the missing partitions are created (the old rows are not visible to queries from
   here until they are moved: run it with the agents idle, at night);
3. an index on the old table's key, so every batch reads only its rows;
4. move, in batches of `--batch-days` (each one its own transaction): `DELETE … RETURNING` from the old table into
   the partitioned table (`ON CONFLICT DO NOTHING`: a row written again meanwhile wins);
5. the empty old table is dropped and the table analysed.

Idempotent: a run stopped anywhere goes on from where it is (an existing `_default_old` means steps 2–3 are done).
Dry run by default; `--apply` changes the database. Never touches `price_ticks`.

    python -m smtrading.storico.repartition                       # dry run, both tables
    python -m smtrading.storico.repartition --apply --table bars_1d
    python -m smtrading.storico.repartition --apply               # bars_1d, then bars_1m

Rows that arrive later in a default partition (a deeper backfill) are moved by running it again."""

import argparse
import asyncio
import logging
import sys
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from smtrading.storico import partitions

log = logging.getLogger("smtrading.storico.repartition")

LOCK_TIMEOUT = "10s"
LOCK_TRIES = 6
BATCH_STATEMENT_TIMEOUT = "15min"


@dataclass(frozen=True)
class Spec:
    table: str
    key: str  # the partition key
    unit: str  # "month" | "year"
    batch_days: int

    @property
    def default(self) -> str:
        return f"{self.table}_default"

    @property
    def old(self) -> str:
        return f"{self.table}_default_old"

    def unit_of(self, value: date | datetime) -> date:
        return date(value.year, value.month, 1) if self.unit == "month" else date(value.year, 1, 1)

    def partition_name(self, first: date) -> str:
        return (partitions.month_name(self.table, first) if self.unit == "month"
                else partitions.year_name(self.table, first.year))

    def partition_ddl(self, first: date) -> str:
        return (partitions.month_ddl(self.table, first) if self.unit == "month"
                else partitions.year_ddl(self.table, first.year))


SPECS = {
    "bars_1d": Spec("bars_1d", "day", "year", 366),
    "bars_1m": Spec("bars_1m", "ts", "month", 7),
}


@dataclass
class Plan:
    spec: Spec
    source: str  # the table the rows are in now: the default partition or the old one of an interrupted run
    detached: bool
    units: dict[date, int]  # first day of the month/year -> rows
    missing: list[date]  # units without their partition

    @property
    def rows(self) -> int:
        return sum(self.units.values())


async def _exists(conn: AsyncConnection, name: str) -> bool:
    return bool(await conn.scalar(text("SELECT to_regclass(:n) IS NOT NULL"), {"n": f"public.{name}"}))


async def make_plan(conn: AsyncConnection, spec: Spec) -> Plan:
    await conn.execute(text("SET TIME ZONE 'UTC'"))  # month boundaries as the partitions' (UTC)
    detached = await _exists(conn, spec.old)
    source = spec.old if detached else spec.default
    units: dict[date, int] = {}
    if await _exists(conn, source):
        trunc = "month" if spec.unit == "month" else "year"
        rows = await conn.execute(text(
            f"SELECT date_trunc('{trunc}', {spec.key})::date AS u, count(*) FROM {source} GROUP BY 1 ORDER BY 1"))
        units = {r[0]: int(r[1]) for r in rows}
    have = {r[0] for r in await conn.execute(text(
        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
        "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = :t"), {"t": spec.table})}
    missing = [u for u in sorted(units) if spec.partition_name(u) not in have]
    return Plan(spec, source, detached, units, missing)


def describe(plan: Plan) -> str:
    s = plan.spec
    if not plan.units:
        return f"{s.table}: nessuna riga in {plan.source}, niente da fare"
    first, last = min(plan.units), max(plan.units)
    return (f"{s.table}: {plan.rows:,} righe in {plan.source} ({'staccata' if plan.detached else 'di riserva'}), "
            f"da {first.isoformat()} a {last.isoformat()}, {len(plan.units)} {'mesi' if s.unit == 'month' else 'anni'}"
            f"; partizioni da creare: {len(plan.missing)}"
            + (f" ({s.partition_name(plan.missing[0])} … {s.partition_name(plan.missing[-1])})" if plan.missing else ""))


async def _detach(engine: AsyncEngine, plan: Plan) -> None:
    """Step 2, one transaction; retried when the lock is not free within LOCK_TIMEOUT."""
    s = plan.spec
    for attempt in range(1, LOCK_TRIES + 1):
        try:
            async with engine.begin() as conn:
                await conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
                await conn.execute(text(f"ALTER TABLE {s.table} DETACH PARTITION {s.default}"))
                await conn.execute(text(f"ALTER TABLE {s.default} RENAME TO {s.old}"))
                await conn.execute(text(partitions.default_ddl(s.table)))
                for u in plan.missing:
                    await conn.execute(text(s.partition_ddl(u)))
            log.info("%s: %s staccata come %s, %d partizioni create", s.table, s.default, s.old, len(plan.missing))
            return
        except Exception as e:  # lock not free within LOCK_TIMEOUT: try again
            if "lock timeout" not in str(e) or attempt == LOCK_TRIES:
                raise
            log.warning("%s: tabella occupata, nuovo tentativo (%d/%d)", s.table, attempt, LOCK_TRIES)
            await asyncio.sleep(5)


async def _ensure_partitions(engine: AsyncEngine, plan: Plan) -> None:
    """An interrupted run: the partitions of the units still in the old table (the new default partition holds
    no rows of their ranges: they were created with the detach)."""
    s = plan.spec
    async with engine.begin() as conn:
        await conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        for u in plan.missing:
            await conn.execute(text(s.partition_ddl(u)))


async def _columns(conn: AsyncConnection, table: str) -> list[str]:
    rows = await conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = :t "
        "ORDER BY ordinal_position"), {"t": table})
    return [r[0] for r in rows]


async def _move(engine: AsyncEngine, spec: Spec, batch_days: int, pause_s: float) -> int:
    """Step 4: batch after batch, oldest first; returns the rows moved."""
    async with engine.connect() as conn:
        cols = ", ".join(await _columns(conn, spec.table))
        lo, hi = (await conn.execute(text(f"SELECT min({spec.key}), max({spec.key}) FROM {spec.old}"))).one()
    if lo is None:
        return 0
    lo_d = lo.date() if isinstance(lo, datetime) else lo
    hi_d = hi.date() if isinstance(hi, datetime) else hi
    step = timedelta(days=batch_days)
    moved, t0, a = 0, time.monotonic(), lo_d
    while a <= hi_d:
        b = a + step
        args = ({"a": datetime(a.year, a.month, a.day, tzinfo=UTC), "b": datetime(b.year, b.month, b.day, tzinfo=UTC)}
                if spec.key == "ts" else {"a": a, "b": b})
        async with engine.begin() as conn:
            await conn.execute(text(f"SET LOCAL statement_timeout = '{BATCH_STATEMENT_TIMEOUT}'"))
            n = (await conn.execute(text(
                f"WITH moved AS (DELETE FROM {spec.old} WHERE {spec.key} >= :a AND {spec.key} < :b "
                f"RETURNING {cols}), ins AS (INSERT INTO {spec.table} ({cols}) SELECT {cols} FROM moved "
                f"ON CONFLICT DO NOTHING RETURNING 1) SELECT (SELECT count(*) FROM moved)"), args)).scalar_one()
        moved += int(n)
        el = time.monotonic() - t0
        log.info("%s: %s → %s, %d righe (totale %d, %.0f righe/s)", spec.table, a, b, n, moved,
                 moved / el if el else 0)
        a = b
        if pause_s:
            await asyncio.sleep(pause_s)
    return moved


async def run(database_url: str, tables: list[str], *, apply: bool, batch_days: int | None = None,
              pause_s: float = 0.0) -> list[Plan]:
    engine = create_async_engine(database_url, isolation_level="AUTOCOMMIT")
    plans = []
    try:
        for name in tables:
            spec = SPECS[name]
            async with engine.connect() as conn:
                plan = await make_plan(conn, spec)
            plans.append(plan)
            log.info("%s%s", "" if apply else "[prova] ", describe(plan))
            if not apply or not plan.units and not plan.detached:
                continue
            t0 = time.monotonic()
            if not plan.detached:
                await _detach(engine, plan)
            elif plan.missing:
                await _ensure_partitions(engine, plan)
            async with engine.connect() as conn:
                await conn.execute(text(f"CREATE INDEX IF NOT EXISTS {spec.old}_key_idx ON {spec.old} ({spec.key})"))
            moved = await _move(engine, spec, batch_days or spec.batch_days, pause_s)
            async with engine.connect() as conn:
                left = await conn.scalar(text(f"SELECT count(*) FROM {spec.old}"))
                if left:
                    raise RuntimeError(f"{spec.old}: {left} righe rimaste, tabella non eliminata")
                await conn.execute(text(f"DROP TABLE {spec.old}"))
                await conn.execute(text(f"ANALYZE {spec.table}"))
            log.info("%s: %d righe spostate in %.0f s, %s eliminata", spec.table, moved, time.monotonic() - t0,
                     spec.old)
    finally:
        await engine.dispose()
    return plans


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--apply", action="store_true", help="cambia il database (senza: solo il piano)")
    p.add_argument("--table", choices=sorted(SPECS), action="append",
                   help="una tabella (ripetibile); predefinito: bars_1d poi bars_1m")
    p.add_argument("--batch-days", type=int, default=None, help="giorni per lotto (1m: 7, 1d: 366)")
    p.add_argument("--pause", type=float, default=0.0, help="secondi di pausa fra un lotto e l'altro")
    p.add_argument("--database-url", default=None, help="predefinito: SMT_DATABASE_URL")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    url = a.database_url
    if url is None:
        from smtrading.common.config import get_settings
        url = get_settings().database_url
    asyncio.run(run(url, a.table or ["bars_1d", "bars_1m"], apply=a.apply, batch_days=a.batch_days,
                    pause_s=a.pause))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
