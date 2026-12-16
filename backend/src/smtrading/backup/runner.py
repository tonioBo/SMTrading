"""The PostgreSQL side of the backups: `pg_dump`, and the restore test's `pg_restore`
into the throwaway database RESTORE_DB on the same server, its sanity queries and its
drop. Tests inject a fake with the same methods (no real pg_dump)."""

import asyncio
import contextlib
import os
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine

RESTORE_DB = "smtrading_restore_test"
# the price history (smtrading.storico) is too big for the nightly dump: the data of its ticks and of its minute and
# daily bars stays out (the tables and every partition are kept, empty, so a restore creates them). The closed months
# of ticks are copied apart once a month (`dump_table`), the bars once a month as a whole (`dump_bars`). The other
# storico tables (news, macro, sentiment, prediction quotes, calendars, backfill progress) are small and stay in.
BARS_TABLES = ("public.bars_1m*", "public.bars_1d*")
EXCLUDED_DATA = ("public.price_ticks*", *BARS_TABLES)
COUNTED_TABLES = ("portfolios", "orders", "fills")
DUMP_TIMEOUT_S = 3600
BARS_TIMEOUT_S = 6 * 3600  # the monthly bars copy: tens of GB at full history
RESTORE_TIMEOUT_S = 3600
STDERR_TAIL = 400


class BackupError(Exception):
    """A step failed; the message is shown in «Salute del sistema» and on Telegram."""


class Runner(Protocol):
    async def dump(self, target: Path) -> None: ...
    async def dump_table(self, table: str, target: Path) -> None: ...
    async def dump_bars(self, target: Path) -> None: ...
    async def tables(self, dump: Path) -> set[str]: ...
    async def restore(self, dump: Path, dbname: str) -> None: ...
    async def inspect(self, dbname: str) -> dict[str, Any]: ...
    async def drop(self, dbname: str) -> None: ...


def pg_args(url: URL) -> tuple[list[str], dict[str, str]]:
    """Connection argv (`-h -p -U`) and environment (PGPASSWORD, never on the argv)."""
    argv = ["--no-password", "-h", url.host or "localhost", "-p", str(url.port or 5432),
            "-U", url.username or ""]
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
           "LANG": os.environ.get("LANG", "C.UTF-8")}
    if url.password:
        env["PGPASSWORD"] = url.password
    return argv, env


def dump_exclusions() -> list[str]:
    return [f"--exclude-table-data={t}" for t in EXCLUDED_DATA]


def bars_dump_args() -> list[str]:
    """The monthly bars copy: the data only (the nightly dump holds the tables), every partition of `bars_1m` and
    `bars_1d`, loaded through the partitioned table (`--load-via-partition-root`) so a restore puts every row in the
    partition of the restored schema, whatever partitions existed when the copy was made."""
    return ["--format=custom", "--data-only", "--load-via-partition-root",
            *[f"--table={t}" for t in BARS_TABLES]]


def _guard(dbname: str, source: str | None) -> None:
    """The restore test only ever touches RESTORE_DB, never the live database."""
    if dbname != RESTORE_DB or dbname == source:
        raise BackupError(f"database di prova non ammesso: {dbname}")


async def _exec(cmd: list[str], env: dict[str, str], timeout: float, *, label: str,
                capture: bool = False) -> bytes:
    """Runs a client binary; its stdout when `capture`. Errors as BackupError with the tail
    of stderr (a password is only ever in the environment, never on the argv)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, env=env,
            stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE)
    except OSError as e:
        raise BackupError(f"{label} non disponibile: {e}") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError as e:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise BackupError(f"{label} oltre {int(timeout)} s") from e
    if proc.returncode != 0:
        tail = err.decode(errors="replace").strip()[-STDERR_TAIL:]
        raise BackupError(f"{label} uscito con {proc.returncode}: {tail}")
    return out or b""


class PgRunner:
    def __init__(self, database_url: str) -> None:
        self.url = make_url(database_url)

    async def _run(self, argv: list[str], timeout: float) -> None:
        conn, env = pg_args(self.url)
        await _exec([argv[0], *conn, *argv[1:]], env, timeout, label=argv[0])

    async def dump(self, target: Path) -> None:
        await self._run(["pg_dump", "--format=custom", *dump_exclusions(), "-d", self.url.database or "",
                         "-f", str(target)], DUMP_TIMEOUT_S)

    async def dump_table(self, table: str, target: Path) -> None:
        """One table (a closed month of ticks), data included."""
        if not table.replace("_", "").isalnum():
            raise BackupError(f"nome di tabella non ammesso: {table}")
        await self._run(["pg_dump", "--format=custom", "-t", f"public.{table}", "-d", self.url.database or "",
                         "-f", str(target)], DUMP_TIMEOUT_S)

    async def dump_bars(self, target: Path) -> None:
        await self._run(["pg_dump", *bars_dump_args(), "-d", self.url.database or "", "-f", str(target)],
                        BARS_TIMEOUT_S)

    async def tables(self, dump: Path) -> set[str]:
        """The tables with data in an archive (`pg_restore --list`: reads the file only, no database)."""
        _, env = pg_args(self.url)
        out = await _exec(["pg_restore", "--list", str(dump)], env, RESTORE_TIMEOUT_S, label="pg_restore --list",
                          capture=True)
        return toc_tables(out.decode(errors="replace"))

    def _engine(self, dbname: str):
        return create_async_engine(self.url.set(database=dbname), isolation_level="AUTOCOMMIT")

    async def restore(self, dump: Path, dbname: str) -> None:
        _guard(dbname, self.url.database)
        engine = self._engine("postgres")
        try:
            async with engine.connect() as conn:
                await conn.execute(text(f'CREATE DATABASE "{dbname}"'))
        finally:
            await engine.dispose()
        await self._run(["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error",
                         "-d", dbname, str(dump)], RESTORE_TIMEOUT_S)

    async def inspect(self, dbname: str) -> dict[str, Any]:
        _guard(dbname, self.url.database)
        engine = self._engine(dbname)
        try:
            async with engine.connect() as conn:
                versions = sorted((await conn.execute(
                    text("SELECT version_num FROM alembic_version"))).scalars())
                counts = {t: int((await conn.execute(
                    text(f"SELECT count(*) FROM {t}"))).scalar_one()) for t in COUNTED_TABLES}
        finally:
            await engine.dispose()
        return {"alembic_versions": versions, "counts": counts}

    async def drop(self, dbname: str) -> None:
        _guard(dbname, self.url.database)
        engine = self._engine("postgres")
        try:
            async with engine.connect() as conn:
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        finally:
            await engine.dispose()


# -- Paperclip --------------------------------------------------------------------------
# Paperclip keeps its company (agents, routines, issues, runs, budgets, settings) in an
# embedded PostgreSQL 18 that listens on 127.0.0.1:54329 inside the `paperclip` container
# only. The compose service `paperclip-db` (smtrading.backup.pgproxy) shares that
# container's network namespace and exposes the port as a Unix socket in a volume shared
# with `backup` alone: `pg_dump` 18 reaches it there, nothing is opened on any network and
# Paperclip's own configuration is not touched. `pg_dump` reads one consistent snapshot.

PAPERCLIP_DB = "paperclip"
PAPERCLIP_USER = "paperclip"
# Paperclip's embedded PostgreSQL has fixed, public credentials (server/src/index.ts of
# Paperclip), reachable only from inside its container; PAPERCLIP_DB_PASSWORD (.env)
# overrides them if that ever changes.
PAPERCLIP_DEFAULT_PASSWORD = "paperclip"
PAPERCLIP_PORT = 54329
PAPERCLIP_PG_BIN = "/usr/lib/postgresql/18/bin"
# tables a complete Paperclip dump must hold (checked in the archive's table of contents)
PAPERCLIP_TABLES = ("companies", "agents", "issues", "routines", "heartbeat_runs",
                    "budget_policies", "cost_events")


def toc_tables(listing: str) -> set[str]:
    """The tables whose data a `pg_restore --list` listing holds (the "TABLE DATA <schema>
    <name> <owner>" entries)."""
    out = set()
    for line in listing.splitlines():
        if line.startswith(";"):
            continue
        parts = line.split()
        for i in range(len(parts) - 3):
            if parts[i] == "TABLE" and parts[i + 1] == "DATA":
                out.add(parts[i + 3])
                break
    return out


class PaperclipRunner:
    """`pg_dump` of Paperclip's database through the Unix socket of `paperclip-db`."""

    def __init__(self, socket_dir: str, *, password: str | None = None,
                 port: int = PAPERCLIP_PORT, bin_dir: str = PAPERCLIP_PG_BIN) -> None:
        self.socket_dir, self.port, self.bin_dir = socket_dir, port, bin_dir
        self.password = password or PAPERCLIP_DEFAULT_PASSWORD

    @classmethod
    def from_env(cls) -> "PaperclipRunner | None":
        """None when the compose file does not wire `paperclip-db` (PAPERCLIP_DB_SOCKET_DIR
        unset): the Paperclip step is then recorded as not configured."""
        socket_dir = os.environ.get("PAPERCLIP_DB_SOCKET_DIR", "").strip()
        if not socket_dir:
            return None
        return cls(socket_dir, password=os.environ.get("PAPERCLIP_DB_PASSWORD") or None,
                   port=int(os.environ.get("PAPERCLIP_DB_PORT") or PAPERCLIP_PORT),
                   bin_dir=os.environ.get("PAPERCLIP_PG_BIN") or PAPERCLIP_PG_BIN)

    def _env(self) -> dict[str, str]:
        return {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "LANG": os.environ.get("LANG", "C.UTF-8"), "PGPASSWORD": self.password,
                "PGCONNECT_TIMEOUT": "10"}

    def _conn(self) -> list[str]:
        return ["--no-password", "-h", self.socket_dir, "-p", str(self.port),
                "-U", PAPERCLIP_USER]

    async def dump(self, target: Path) -> None:
        await _exec([f"{self.bin_dir}/pg_dump", *self._conn(), "--format=custom",
                     "-d", PAPERCLIP_DB, "-f", str(target)], self._env(), DUMP_TIMEOUT_S,
                    label="pg_dump di Paperclip")

    async def tables(self, dump: Path) -> set[str]:
        """The tables with data in the archive (`pg_restore --list`, no database needed)."""
        out = await _exec([f"{self.bin_dir}/pg_restore", "--list", str(dump)], self._env(),
                          RESTORE_TIMEOUT_S, label="pg_restore --list di Paperclip",
                          capture=True)
        return toc_tables(out.decode(errors="replace"))
