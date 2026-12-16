"""Backup runs, restore tests, their schedule and their record.

- Backup (every day at BACKUP_AT local time, or on request from the portal): `pg_dump
  --format=custom` into the first usable destination as `<name>.partial`, its sha256,
  the config bundle (agent instructions exported for Paperclip, the compose file and
  `.env.example`; never `.env` or keys), then into every BACKUP_DIRS destination (copy to
  `.partial`, atomic rename, sidecar) and the retention there. `ok` when every
  destination has it, `parziale` when only some, `non riuscito` when none.
- Paperclip (same run, its own status in `paperclip`): `pg_dump` of Paperclip's embedded
  database through the `paperclip-db` socket (`runner.PaperclipRunner`), as
  `paperclip-YYYYMMDD-HHMM.dump` with its sha256, checked with `pg_restore --list` (the
  key tables must be in it), into every destination; same retention as the set.
  Independent of the SMTrading dump: one failing never stops the other.
- Restore test (Sunday at RESTORE_AT): the newest dump whose sha256 matches its sidecar
  is restored into RESTORE_DB, which must be at the alembic head and hold portfolios,
  orders and fills; the database is dropped in every case.
- Price history out of the nightly dump: the data of its ticks and of its minute and daily bars stays out
  (`runner.EXCLUDED_DATA`; the tables are in, empty), the rest of the storico (news, macro, sentiment...) stays in.
- Monthly bars copy (the 1st of the month at BARS_AT, and at once when none was ever made): the data of every
  partition of `bars_1m` and `bars_1d` (`runner.dump_bars`) into `bars/` of every destination as
  `bars-YYYYMMDD-HHMM.dump` with its sha256; the newest `bars_keep` (3) are kept there. `ok` / `parziale` /
  `non riuscito` like the nightly one, in `last_bars`; one not ok is tried again after the next nightly backup.
- Monthly ticks copy (the 1st of the month at TICKS_AT): every closed month of `price_ticks` not copied yet is dumped on its own
  into `ticks/` of every destination (`price_ticks_yYYYYmMM.dump` and its sha256), once. Never deleted by the
  retention.
- Weekly minute bars copy (review 15/12; Wednesday at WEEK_BARS_AT, and at the first start): the partition of
  `bars_1m` of the current month (`runner.dump_table`, schema and data) into `bars_settimana/` of every destination as
  `bars_1m_yYYYYmMM-YYYYMMDD-HHMM.dump` with its sha256; the newest WEEK_BARS_KEEP kept there. With the monthly copy
  of the 1st, at most a week of minute bars is uncopied. Restore one: `pg_restore --data-only -t <partition>`.
- Ticks kept in the database (D1, Matteo 15/12; every night at TICKS_PRUNE_AT): the months of `price_ticks` older than
  TICKS_KEEP_MONTHS whole months before the current one are dropped, each ONLY when its copy is verified: an ok record
  in `ticks_dumps`, the file in `ticks/` of EVERY destination matching its sha256 sidecar, and its archive listing the
  partition's data (`pg_restore --list`). Anything not verified is kept, recorded in `last_ticks_prune` («Salute del
  sistema», backup section) and alerted once per change. The default partition is never touched.
- Record: `app_settings` `backup.state` (last run of each kind, last fully ok backup,
  history, files of each destination); a portal request is `backup.request`. A failed
  or partial run queues a Telegram message (category `system`)."""

import asyncio
import logging
import os
import re
import shutil
import time as _time
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.backup import files
from smtrading.backup.runner import (
    COUNTED_TABLES,
    PAPERCLIP_TABLES,
    RESTORE_DB,
    BackupError,
    PaperclipRunner,
    Runner,
)
from smtrading.common.logsetup import redact_log_text
from smtrading.risk.models import AppSetting
from smtrading.telegram.outbox import enqueue

log = logging.getLogger(__name__)

STATE_KEY = "backup.state"
REQUEST_KEY = "backup.request"
BACKUP_AT = time(3, 30)
RESTORE_AT = time(4, 0)
RESTORE_WEEKDAY = 6  # Sunday
TICKS_AT = time(4, 30)  # the 1st of every month
BARS_AT = time(4, 45)  # the 1st of every month, after the ticks
TICKS_DIR = "ticks"
TICKS_HISTORY = 36
TICKS_PRUNE_AT = time(5, 15)  # every night, after the copies of 04:30 (1st of the month) and 05:00 (Wednesday)
TICKS_KEEP_MONTHS = 3  # whole months kept before the current one (on 16/12: September to December)
TICKS_DROP_LOCK_TIMEOUT = "10s"  # the drop waits at most this for the writers of the parent table
# review 15/12: the monthly bars copy leaves up to a month of minute bars uncopied (the IEX minutes cannot be
# downloaded again): every Wednesday at WEEK_BARS_AT the partition of `bars_1m` of the current month (about 3.5 GB at
# the end of a month, 12/2026) is copied into WEEK_BARS_DIR, the newest WEEK_BARS_KEEP kept per folder
WEEK_BARS_AT = time(5, 0)
WEEK_BARS_WEEKDAY = 2  # Wednesday
WEEK_BARS_DIR = "bars_settimana"
WEEK_BARS_KEEP = 2
HISTORY = 30
POLL_S = 15.0  # the service's pass interval (a portal request waits at most this)
MAX_ERROR = 300
OK, PARTIAL, FAILED = "ok", "parziale", "non riuscito"
NOT_CONFIGURED = "non configurato"


def _now_iso(now: datetime) -> str:
    return now.astimezone(UTC).isoformat()


def _short(e: BaseException | str) -> str:
    msg = (str(e) or type(e).__name__) if isinstance(e, BaseException) else e
    return redact_log_text(" ".join(msg.split()))[:MAX_ERROR]


@dataclass
class BackupConfig:
    dirs: list[Path]
    tz: str = "Europe/Rome"
    # the config bundle: archive folder name -> source (file or folder); missing ones skipped
    bundle_sources: dict[str, Path] = field(default_factory=dict)
    alembic_ini: Path = Path("alembic.ini")
    daily: int = files.KEEP_DAILY
    monthly: int = files.KEEP_MONTHLY
    bars_keep: int = files.KEEP_BARS

    @classmethod
    def from_env(cls, tz: str, agent_dir: str) -> "BackupConfig":
        return cls(
            dirs=files.parse_dirs(os.environ.get("BACKUP_DIRS")), tz=tz,
            bundle_sources={
                "agent-instructions": Path(agent_dir),
                "config": Path(os.environ.get("SMT_BACKUP_CONFIG_DIR", "/restore-config")),
            },
            alembic_ini=Path(os.environ.get("SMT_ALEMBIC_INI", "alembic.ini")),
        )


def alembic_heads(ini: Path) -> list[str]:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(ini))
    loc = cfg.get_main_option("script_location") or "migrations"
    if not Path(loc).is_absolute():
        cfg.set_main_option("script_location", str(ini.resolve().parent / loc))
    return sorted(ScriptDirectory.from_config(cfg).get_heads())


RESTORE_NOTES = """SMTrading - restore bundle ({stamp})

This archive goes with {dump} (same time stamp). It holds the agents' instructions as
exported for Paperclip (agent-instructions/) and the configuration needed to rebuild the
stack without secrets (config/: docker-compose.yml, .env.example). Paperclip's database
(agents, routines, tasks, runs, budgets, settings) is next to it as {paperclip}.

NOT included, on purpose: .env and every key. The database keeps the connector and
broker credentials encrypted with SMT_MASTER_KEY: without that key (kept by the owner,
separately from these backups) they cannot be decrypted and must be entered again.
Likewise Paperclip's secrets are encrypted with its own master key
(instances/default/secrets/master.key in the Paperclip volume), kept by the owner.

Restore steps: README of the project, section «Backup e ripristino».
"""


# -- state ------------------------------------------------------------------------------

def _empty_state() -> dict[str, Any]:
    return {"last_backup": None, "last_ok_at": None, "last_ok_name": None,
            "last_paperclip_ok_at": None, "last_paperclip_ok_name": None,
            "last_restore_test": None, "history": [], "destinations": [],
            "scheduled_backup_for": None, "scheduled_restore_for": None,
            "scheduled_ticks_for": None, "ticks_dumps": [],
            "last_bars": None, "last_bars_ok_at": None, "last_bars_ok_name": None,
            "scheduled_bars_for": None, "bars_destinations": [],
            "last_week_bars": None, "scheduled_week_bars_for": None,
            "last_ticks_prune": None, "scheduled_ticks_prune_for": None}


async def load_state(session: AsyncSession) -> dict[str, Any]:
    raw = await session.scalar(select(AppSetting.value).where(AppSetting.key == STATE_KEY))
    state = _empty_state()
    if isinstance(raw, dict):
        state.update({k: v for k, v in raw.items() if k in state})
    return state


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    stmt = insert(AppSetting).values(key=STATE_KEY, value=state)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"],
                                                     set_={"value": state}))


async def load_request(session: AsyncSession) -> dict[str, Any] | None:
    raw = await session.scalar(select(AppSetting.value).where(AppSetting.key == REQUEST_KEY))
    return raw if isinstance(raw, dict) else None


async def request_run(session: AsyncSession, *, by: str, restore_test: bool,
                      now: datetime | None = None) -> dict[str, Any]:
    """Asks the backup service for a run now (it looks every POLL_S seconds). A request
    already waiting is kept (a restore test asked now is added to it)."""
    current = await load_request(session)
    value = current or {"requested_at": _now_iso(now or datetime.now(UTC)), "by": by,
                        "restore_test": False}
    value = {**value, "restore_test": bool(value.get("restore_test")) or restore_test}
    stmt = insert(AppSetting).values(key=REQUEST_KEY, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"],
                                                     set_={"value": value}))
    return value


def _push_history(state: dict[str, Any], result: dict[str, Any]) -> None:
    row = {k: result.get(k) for k in (
        "kind", "status", "trigger", "started_at", "duration_s", "size_bytes", "name",
        "error")}
    if result["kind"] == "backup":
        row["paperclip_status"] = (result.get("paperclip") or {}).get("status")
    state["history"] = ([row] + list(state.get("history") or []))[:HISTORY]


def _paperclip_alert(pc: dict[str, Any] | None) -> str | None:
    if not pc or pc.get("status") in (OK, NOT_CONFIGURED):
        return None
    if pc["status"] == PARTIAL:
        return f"💾 Backup di Paperclip parziale: {pc['name']} ({pc['error']})"
    return f"💾 Backup di Paperclip non riuscito: {pc['error']}"


def _alert_text(result: dict[str, Any]) -> str | None:
    if result["kind"] == "backup":
        lines = []
        if result["status"] == FAILED:
            lines.append(f"💾 Backup non riuscito: {result['error']}")
        elif result["status"] == PARTIAL:
            bad = [d["dir"] for d in result["destinations"] if not d["ok"]]
            lines.append(f"💾 Backup parziale: {result['name']} non copiato in "
                         f"{', '.join(bad)} ({result['error']})")
        if text := _paperclip_alert(result.get("paperclip")):
            lines.append(text)
        return "\n".join(lines) or None
    if result["kind"] == "bars":
        if result["status"] == FAILED:
            return f"💾 Copia mensile delle candele non riuscita: {result['error']}"
        if result["status"] == PARTIAL:
            bad = [d["dir"] for d in result["destinations"] if not d["ok"]]
            return (f"💾 Copia mensile delle candele parziale: {result['name']} non copiata in "
                    f"{', '.join(bad)} ({result['error']})")
        return None
    if result["status"] != OK:
        return f"💾 Prova di ripristino del backup non riuscita: {result['error']}"
    return None


async def record(sm: async_sessionmaker[AsyncSession], result: dict[str, Any], *,
                 inventory: list[dict[str, Any]] | None = None,
                 mark: dict[str, str] | None = None, clear_request: dict | None = None
                 ) -> None:
    """Stores a run (and the destinations' files), queues the Telegram alert of a failed
    or partial one, clears the portal request it served; one transaction."""
    async with sm() as session, session.begin():
        state = await load_state(session)
        if result["kind"] == "backup":
            state["last_backup"] = result
            if result["status"] == OK:
                state["last_ok_at"], state["last_ok_name"] = result["finished_at"], result["name"]
            pc = result.get("paperclip") or {}
            if pc.get("status") == OK:
                state["last_paperclip_ok_at"] = result["finished_at"]
                state["last_paperclip_ok_name"] = pc["name"]
        elif result["kind"] == "bars":
            state["last_bars"] = result
            if result["status"] == OK:
                state["last_bars_ok_at"], state["last_bars_ok_name"] = result["finished_at"], result["name"]
        else:
            state["last_restore_test"] = result
        _push_history(state, result)
        if inventory is not None and result["kind"] == "bars":
            state["bars_destinations"] = inventory
        elif inventory is not None:
            state["destinations"] = inventory
        state.update(mark or {})
        await save_state(session, state)
        if clear_request is not None and await load_request(session) == clear_request:
            await session.execute(delete(AppSetting).where(AppSetting.key == REQUEST_KEY))
        text = _alert_text(result)
        if text:
            await enqueue(session, source="system:sorv", category="system", level="warning",
                          text=text)


# -- backup -----------------------------------------------------------------------------

def _copy_into(src: Path, dest_dir: Path, name: str) -> Path:
    target = dest_dir / name
    tmp = dest_dir / (name + files.PARTIAL_SUFFIX)
    if src.resolve() != tmp.resolve():
        shutil.copyfile(src, tmp)
    os.replace(tmp, target)
    return target


def _inventory(dirs: list[Path]) -> list[dict[str, Any]]:
    out = []
    for d in dirs:
        try:
            out.append({"dir": str(d), "files": files.inventory(d), "error": None})
        except OSError as e:
            out.append({"dir": str(d), "files": [], "error": _short(e)})
    return out


async def run_paperclip(paperclip: PaperclipRunner | None, dirs: list[Path], st: str
                        ) -> dict[str, Any]:
    """Paperclip's database into every destination (staged in the first usable one); never
    raises. `non configurato` without a runner (no `paperclip-db` in the compose file)."""
    name = files.paperclip_name(st)
    res: dict[str, Any] = {"name": name, "size_bytes": None, "sha256": None,
                           "status": FAILED, "error": None, "destinations": []}
    if paperclip is None:
        res.update(status=NOT_CONFIGURED,
                   error="servizio paperclip-db non collegato (PAPERCLIP_DB_SOCKET_DIR)")
        return res
    staged: Path | None = None
    try:
        usable = []
        for d in dirs:
            try:
                await asyncio.to_thread(d.mkdir, parents=True, exist_ok=True)
                usable.append(d)
            except OSError:
                continue
        if not usable:
            raise BackupError("nessuna cartella di destinazione disponibile")
        staged = usable[0] / (name + files.PARTIAL_SUFFIX)
        await paperclip.dump(staged)
        size = (await asyncio.to_thread(staged.stat)).st_size
        if size == 0:
            raise BackupError("pg_dump di Paperclip ha prodotto un file vuoto")
        missing = sorted(set(PAPERCLIP_TABLES) - await paperclip.tables(staged))
        if missing:
            raise BackupError(f"dump di Paperclip senza le tabelle {', '.join(missing)}")
        digest = await asyncio.to_thread(files.sha256_file, staged)
        res.update(size_bytes=size, sha256=digest)
        errors = []
        for d in sorted(usable, key=lambda x: x == usable[0]):  # the staging folder last
            try:
                target = await asyncio.to_thread(_copy_into, staged, d, name)
                await asyncio.to_thread(files.write_sidecar, target, digest)
                res["destinations"].append(str(d))
            except OSError as e:
                errors.append(f"{d}: {_short(e)}")
        errors += [f"{d}: cartella non disponibile" for d in dirs if d not in usable]
        copied = len(res["destinations"])
        res["status"] = OK if copied == len(dirs) else PARTIAL if copied else FAILED
        res["error"] = "; ".join(errors)[:MAX_ERROR] or None
    except Exception as e:  # recorded and alerted, never raised
        log.exception("paperclip backup failed")
        res["status"], res["error"] = FAILED, _short(e)
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                log.warning("cannot remove %s", staged)
    return res


async def run_backup(sm: async_sessionmaker[AsyncSession], runner: Runner, cfg: BackupConfig,
                     *, now: datetime | None = None, trigger: str = "programmato",
                     mark: dict[str, str] | None = None, clear_request: dict | None = None,
                     paperclip: PaperclipRunner | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    t0 = _time.monotonic()
    st = files.stamp(now, cfg.tz)
    name, bundle = files.dump_name(st), files.config_name(st)
    result: dict[str, Any] = {
        "kind": "backup", "trigger": trigger, "started_at": _now_iso(now), "name": name,
        "config_name": bundle, "size_bytes": None, "sha256": None, "destinations": [],
        "status": FAILED, "error": None}
    dests = {d: {"dir": str(d), "ok": False, "error": None, "deleted": []} for d in cfg.dirs}
    staging: Path | None = None
    staged: list[Path] = []
    try:
        if not cfg.dirs:
            raise BackupError("nessuna cartella di destinazione (BACKUP_DIRS vuoto)")
        for d in cfg.dirs:  # created at run time when missing
            try:
                await asyncio.to_thread(d.mkdir, parents=True, exist_ok=True)
                if staging is None:
                    staging = d
            except OSError as e:
                dests[d]["error"] = f"cartella non disponibile: {_short(e)}"
        if staging is None:
            raise BackupError("nessuna cartella di destinazione disponibile")
        tmp_dump = staging / (name + files.PARTIAL_SUFFIX)
        tmp_bundle = staging / (bundle + files.PARTIAL_SUFFIX)
        staged = [tmp_dump, tmp_bundle]
        await runner.dump(tmp_dump)
        size = (await asyncio.to_thread(tmp_dump.stat)).st_size
        if size == 0:
            raise BackupError("pg_dump ha prodotto un file vuoto")
        digest = await asyncio.to_thread(files.sha256_file, tmp_dump)
        await asyncio.to_thread(files.build_config_bundle, tmp_bundle, cfg.bundle_sources,
                                RESTORE_NOTES.format(stamp=st, dump=name,
                                                     paperclip=files.paperclip_name(st)))
        bundle_digest = await asyncio.to_thread(files.sha256_file, tmp_bundle)
        result.update(size_bytes=size, sha256=digest)
        # the staging folder last: its .partial files are the source of the copies
        for d in sorted(cfg.dirs, key=lambda x: x == staging):
            if dests[d]["error"]:
                continue
            try:
                for src, n, h in ((tmp_dump, name, digest), (tmp_bundle, bundle, bundle_digest)):
                    target = await asyncio.to_thread(_copy_into, src, d, n)
                    await asyncio.to_thread(files.write_sidecar, target, h)
                dests[d]["ok"] = True
                dests[d]["deleted"] = await asyncio.to_thread(
                    files.apply_retention, d, cfg.daily, cfg.monthly)
            except OSError as e:
                dests[d]["error"] = _short(e)
        oks = sum(1 for v in dests.values() if v["ok"])
        result["status"] = OK if oks == len(dests) else PARTIAL if oks else FAILED
        errors = [f"{v['dir']}: {v['error']}" for v in dests.values() if v["error"]]
        result["error"] = "; ".join(errors)[:MAX_ERROR] or None
    except Exception as e:  # recorded and alerted, never raised
        log.exception("backup failed")
        result["status"], result["error"] = FAILED, _short(e)
    finally:
        for p in staged:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                log.warning("cannot remove %s", p)
    result["paperclip"] = await run_paperclip(paperclip, cfg.dirs, st)
    result["destinations"] = list(dests.values())
    result["finished_at"] = _now_iso(datetime.now(UTC))
    result["duration_s"] = round(_time.monotonic() - t0, 1)
    log.info("backup %s: %s (%s bytes, %.1f s) %s; paperclip %s %s", name, result["status"],
             result["size_bytes"], result["duration_s"], result["error"] or "",
             result["paperclip"]["status"], result["paperclip"]["error"] or "")
    await record(sm, result, inventory=await asyncio.to_thread(_inventory, cfg.dirs),
                 mark=mark, clear_request=clear_request)
    return result


# -- restore test -----------------------------------------------------------------------

def latest_dump(dirs: list[Path]) -> Path | None:
    """The newest dump of any destination (by the time in its name)."""
    best: tuple[datetime, Path] | None = None
    for d in dirs:
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for p in entries:
            st = files.parse_stamp(p.name)
            if st and files.is_smtrading_dump(p.name) and p.is_file() and (
                    best is None or st > best[0]):
                best = (st, p)
    return best[1] if best else None


async def run_restore_test(sm: async_sessionmaker[AsyncSession], runner: Runner,
                           cfg: BackupConfig, *, now: datetime | None = None,
                           trigger: str = "programmato", mark: dict[str, str] | None = None,
                           clear_request: dict | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    t0 = _time.monotonic()
    result: dict[str, Any] = {"kind": "restore_test", "trigger": trigger,
                              "started_at": _now_iso(now), "name": None, "size_bytes": None,
                              "database": RESTORE_DB, "checks": {}, "status": FAILED,
                              "error": None}
    created = False
    try:
        dump = await asyncio.to_thread(latest_dump, cfg.dirs)
        if dump is None:
            raise BackupError("nessun backup da provare")
        result["name"], result["dir"] = dump.name, str(dump.parent)
        result["size_bytes"] = dump.stat().st_size
        if not await asyncio.to_thread(files.verify, dump):
            raise BackupError(f"{dump.name}: impronta sha256 mancante o diversa")
        await runner.drop(RESTORE_DB)  # a leftover of an interrupted test
        created = True
        await runner.restore(dump, RESTORE_DB)
        info = await runner.inspect(RESTORE_DB)
        heads = await asyncio.to_thread(alembic_heads, cfg.alembic_ini)
        versions = sorted(info.get("alembic_versions") or [])
        counts = info.get("counts") or {}
        result["checks"] = {"alembic_versions": versions, "alembic_heads": heads,
                            "counts": counts}
        problems = []
        if versions != heads:
            problems.append(f"versione dello schema {', '.join(versions) or 'assente'} "
                            f"invece di {', '.join(heads)}")
        problems += [f"nessuna riga in {t}" for t in COUNTED_TABLES if not counts.get(t)]
        if problems:
            raise BackupError("; ".join(problems))
        result["status"] = OK
    except Exception as e:  # recorded and alerted, never raised
        log.exception("restore test failed")
        result["status"], result["error"] = FAILED, _short(e)
    finally:
        if created:
            try:
                await runner.drop(RESTORE_DB)
            except Exception as e:
                log.exception("cannot drop %s", RESTORE_DB)
                extra = f"database di prova non eliminato: {_short(e)}"
                result["error"] = f"{result['error']}; {extra}" if result["error"] else extra
    result["finished_at"] = _now_iso(datetime.now(UTC))
    result["duration_s"] = round(_time.monotonic() - t0, 1)
    log.info("restore test %s: %s %s", result["name"], result["status"], result["error"] or "")
    await record(sm, result, mark=mark, clear_request=clear_request)
    return result


# -- monthly bars copy ------------------------------------------------------------------

def _bars_inventory(dirs: list[Path]) -> list[dict[str, Any]]:
    out = []
    for d in dirs:
        try:
            out.append({"dir": str(d), "files": files.bars_inventory(d / files.BARS_DIR), "error": None})
        except OSError as e:
            out.append({"dir": str(d), "files": [], "error": _short(e)})
    return out


async def run_bars_dump(sm: async_sessionmaker[AsyncSession], runner: Runner, cfg: BackupConfig, *,
                        now: datetime | None = None, trigger: str = "programmato",
                        mark: dict[str, str] | None = None) -> dict[str, Any]:
    """The price bars (data of every `bars_1m` / `bars_1d` partition) into `bars/` of every destination, staged in
    the first usable one; retention of `bars_keep` copies per folder. Recorded and alerted, never raised."""
    now = now or datetime.now(UTC)
    t0 = _time.monotonic()
    name = files.bars_name(files.stamp(now, cfg.tz))
    result: dict[str, Any] = {"kind": "bars", "trigger": trigger, "started_at": _now_iso(now), "name": name,
                              "size_bytes": None, "sha256": None, "destinations": [], "status": FAILED,
                              "error": None}
    dests = {d: {"dir": str(d), "ok": False, "error": None, "deleted": []} for d in cfg.dirs}
    staging: Path | None = None
    staged: Path | None = None
    try:
        if not cfg.dirs:
            raise BackupError("nessuna cartella di destinazione (BACKUP_DIRS vuoto)")
        for d in cfg.dirs:
            try:
                await asyncio.to_thread((d / files.BARS_DIR).mkdir, parents=True, exist_ok=True)
                if staging is None:
                    staging = d
            except OSError as e:
                dests[d]["error"] = f"cartella non disponibile: {_short(e)}"
        if staging is None:
            raise BackupError("nessuna cartella di destinazione disponibile")
        staged = staging / files.BARS_DIR / (name + files.PARTIAL_SUFFIX)
        await runner.dump_bars(staged)
        size = (await asyncio.to_thread(staged.stat)).st_size
        if size == 0:
            raise BackupError("pg_dump delle candele ha prodotto un file vuoto")
        digest = await asyncio.to_thread(files.sha256_file, staged)
        result.update(size_bytes=size, sha256=digest)
        for d in sorted(cfg.dirs, key=lambda x: x == staging):  # the staging folder last
            if dests[d]["error"]:
                continue
            try:
                target = await asyncio.to_thread(_copy_into, staged, d / files.BARS_DIR, name)
                await asyncio.to_thread(files.write_sidecar, target, digest)
                dests[d]["ok"] = True
                dests[d]["deleted"] = await asyncio.to_thread(
                    files.apply_bars_retention, d / files.BARS_DIR, cfg.bars_keep)
            except OSError as e:
                dests[d]["error"] = _short(e)
        oks = sum(1 for v in dests.values() if v["ok"])
        result["status"] = OK if oks == len(dests) else PARTIAL if oks else FAILED
        errors = [f"{v['dir']}: {v['error']}" for v in dests.values() if v["error"]]
        result["error"] = "; ".join(errors)[:MAX_ERROR] or None
    except Exception as e:  # recorded and alerted, never raised
        log.exception("bars copy failed")
        result["status"], result["error"] = FAILED, _short(e)
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                log.warning("cannot remove %s", staged)
    result["destinations"] = list(dests.values())
    result["finished_at"] = _now_iso(datetime.now(UTC))
    result["duration_s"] = round(_time.monotonic() - t0, 1)
    log.info("bars copy %s: %s (%s bytes, %.1f s) %s", name, result["status"], result["size_bytes"],
             result["duration_s"], result["error"] or "")
    await record(sm, result, inventory=await asyncio.to_thread(_bars_inventory, cfg.dirs), mark=mark)
    return result


def bars_due(state: dict[str, Any], now: datetime, tz: str) -> tuple[bool, str]:
    """(due, occurrence of the monthly slot): due at the 1st-of-the-month slot not handled yet (the first start
    after the deploy included: nothing recorded), and again after a nightly backup when the last copy was not ok
    or no copy is on disk any more (at most once a night, never in a loop)."""
    occ = last_monthly(now, tz, BARS_AT).isoformat()
    handled = state.get("scheduled_bars_for")
    if handled is None or handled < occ:
        return True, occ
    last = state.get("last_bars") or {}
    on_disk = any(d.get("files") for d in state.get("bars_destinations") or [])
    if last.get("status") == OK and on_disk:
        return False, occ
    night = last_occurrence(now, tz, BACKUP_AT).isoformat()
    return (last.get("started_at") or "") < night, occ


# -- monthly ticks copy -----------------------------------------------------------------

async def run_ticks_dump(sm: async_sessionmaker[AsyncSession], runner: Runner, cfg: BackupConfig, *,
                         now: datetime | None = None, mark: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Copy every closed month of ticks not copied yet; returns one result per month tried."""
    from smtrading.storico.partitions import closed_tick_partitions

    now = now or datetime.now(UTC)
    async with sm() as session:
        done = {d["name"] for d in (await load_state(session)).get("ticks_dumps") or [] if d.get("status") == OK}
        todo = [n for n in await closed_tick_partitions(session, now) if n not in done]
    results: list[dict[str, Any]] = []
    for table in todo:
        name = f"{table}{files.DUMP_SUFFIX}"
        res: dict[str, Any] = {"name": table, "at": _now_iso(now), "size_bytes": None, "status": FAILED,
                               "error": None}
        staged: Path | None = None
        try:
            dirs = []
            for d in cfg.dirs:
                try:
                    await asyncio.to_thread((d / TICKS_DIR).mkdir, parents=True, exist_ok=True)
                    dirs.append(d / TICKS_DIR)
                except OSError:
                    continue
            if not dirs:
                raise BackupError("nessuna cartella di destinazione disponibile")
            staged = dirs[0] / (name + files.PARTIAL_SUFFIX)
            await runner.dump_table(table, staged)
            res["size_bytes"] = (await asyncio.to_thread(staged.stat)).st_size
            digest = await asyncio.to_thread(files.sha256_file, staged)
            copied = 0
            for d in sorted(dirs, key=lambda x: x == dirs[0]):  # the staging folder last
                try:
                    target = await asyncio.to_thread(_copy_into, staged, d, name)
                    await asyncio.to_thread(files.write_sidecar, target, digest)
                    copied += 1
                except OSError as e:
                    res["error"] = _short(e)
            res["status"] = OK if copied == len(cfg.dirs) else PARTIAL if copied else FAILED
        except Exception as e:  # recorded and alerted, never raised
            log.exception("ticks copy of %s failed", table)
            res["error"] = _short(e)
        finally:
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    log.warning("cannot remove %s", staged)
        results.append(res)
    async with sm() as session, session.begin():
        state = await load_state(session)
        state["ticks_dumps"] = (results + list(state.get("ticks_dumps") or []))[:TICKS_HISTORY]
        state.update(mark or {})
        await save_state(session, state)
        bad = [r for r in results if r["status"] != OK]
        if bad:
            await enqueue(session, source="system:sorv", category="system", level="warning",
                          text=("💾 Copia mensile dei prezzi non riuscita: "
                                + "; ".join(f"{r['name']} ({r['error'] or r['status']})" for r in bad))[:3800])
    return results


# -- ticks kept in the database: 3 months (D1, Matteo 15/12) -------------------------------------------------------

async def _verify_ticks_copy(runner: Runner, cfg: BackupConfig, table: str, recorded: set[str]) -> str | None:
    """None when the copy of `table` is verified in the backup, else why not (Italian, for the page and Telegram)."""
    if table not in recorded:
        return "nessuna copia riuscita registrata"
    if not cfg.dirs:
        return "nessuna cartella di backup configurata"
    name = f"{table}{files.DUMP_SUFFIX}"
    for d in cfg.dirs:
        f = d / TICKS_DIR / name
        try:
            exists = await asyncio.to_thread(f.is_file)
            if not exists:
                return f"manca la copia in {d}"
            if files.read_sidecar(f) is None:
                return f"manca il codice di controllo (.sha256) in {d}"
            if not await asyncio.to_thread(files.verify, f):
                return f"la copia in {d} non corrisponde al suo codice di controllo"
        except OSError as e:
            return f"copia in {d} non leggibile: {_short(e)}"
    try:
        held = await runner.tables(cfg.dirs[0] / TICKS_DIR / name)
    except Exception as e:  # noqa: BLE001  not verified: kept
        return f"elenco dell'archivio non leggibile: {_short(e)}"
    if table not in held:
        return "l'archivio non contiene i dati del mese"
    return None


async def _drop_tick_partition(sm: async_sessionmaker[AsyncSession], table: str) -> None:
    from sqlalchemy import text

    if not re.fullmatch(r"price_ticks_y\d{4}m\d{2}", table):
        raise BackupError(f"nome di partizione non ammesso: {table}")
    async with sm() as session, session.begin():
        await session.execute(text(f"SET LOCAL lock_timeout = '{TICKS_DROP_LOCK_TIMEOUT}'"))
        await session.execute(text(f"ALTER TABLE price_ticks DETACH PARTITION {table}"))
        await session.execute(text(f"DROP TABLE {table}"))


async def run_ticks_prune(sm: async_sessionmaker[AsyncSession], runner: Runner, cfg: BackupConfig, *,
                          now: datetime | None = None, mark: dict[str, str] | None = None) -> dict[str, Any]:
    """Drop the months of ticks older than TICKS_KEEP_MONTHS whose copy is verified (module doc). Idempotent; never
    raises; recorded in `last_ticks_prune`, alerted when the months not dropped (or their reasons) change."""
    from smtrading.storico import partitions

    now = now or datetime.now(UTC)
    this = now.astimezone(UTC).date().replace(day=1)
    keep_from = partitions.month_name("price_ticks", partitions._add_months(this, -TICKS_KEEP_MONTHS))
    res: dict[str, Any] = {"at": _now_iso(now), "kept_from": keep_from, "dropped": [], "skipped": [], "error": None}
    try:
        async with sm() as session:
            state = await load_state(session)
            old = [n for n in await partitions.closed_tick_partitions(session, now) if n < keep_from]
        recorded = {d.get("name") for d in state.get("ticks_dumps") or [] if d.get("status") == OK}
        for table in old:
            why = await _verify_ticks_copy(runner, cfg, table, recorded)
            if why is None:
                try:
                    await _drop_tick_partition(sm, table)
                    res["dropped"].append(table)
                    log.info("ticks: %s dropped from the database (copy verified in %d destinations)", table,
                             len(cfg.dirs))
                    continue
                except Exception as e:  # noqa: BLE001  e.g. the lock timeout: tried again next night
                    why = f"non tolto dal database: {_short(e)}"
            res["skipped"].append({"name": table, "reason": why})
            log.warning("ticks: %s kept in the database: %s", table, why)
    except Exception as e:  # recorded, never raised
        log.exception("ticks prune failed")
        res["error"] = _short(e)
    async with sm() as session, session.begin():
        state = await load_state(session)
        prev = state.get("last_ticks_prune") or {}
        state["last_ticks_prune"] = res
        state.update(mark or {})
        await save_state(session, state)
        problems = [(x["name"], x["reason"]) for x in res["skipped"]] + ([("", res["error"])] if res["error"] else [])
        before = [(x.get("name"), x.get("reason")) for x in prev.get("skipped") or []] + (
            [("", prev["error"])] if prev.get("error") else [])
        if problems and problems != before:
            await enqueue(session, source="system:sorv", category="system", level="warning",
                          text=("💾 Prezzi tick: mesi vecchi non tolti dal database (copia nel backup non verificata, "
                                "nessun dato cancellato): "
                                + "; ".join(f"{n} ({r})" if n else r for n, r in problems))[:3800])
    return res


# -- weekly copy of the current month's minute bars (review 15/12) ---------------------------------------------------

async def run_week_bars_dump(sm: async_sessionmaker[AsyncSession], runner: Runner, cfg: BackupConfig, *,
                             now: datetime | None = None, mark: dict[str, str] | None = None
                             ) -> dict[str, Any] | None:
    """The partition of `bars_1m` of the current (UTC) month into WEEK_BARS_DIR of every destination; None when that
    partition does not exist (nothing to copy). Recorded (`last_week_bars`) and alerted, never raised."""
    from smtrading.storico import partitions

    now = now or datetime.now(UTC)
    table = partitions.month_name("bars_1m", now.astimezone(UTC).date().replace(day=1))
    async with sm() as session:
        present = table in await partitions.existing(session)
    if not present:
        if mark:
            async with sm() as session, session.begin():
                state = await load_state(session)
                state.update(mark)
                await save_state(session, state)
        return None
    name = f"{table}-{files.stamp(now, cfg.tz)}{files.DUMP_SUFFIX}"
    res: dict[str, Any] = {"table": table, "name": name, "at": _now_iso(now), "size_bytes": None,
                           "status": FAILED, "error": None, "deleted": []}
    staged: Path | None = None
    try:
        dirs = []
        for d in cfg.dirs:
            try:
                await asyncio.to_thread((d / WEEK_BARS_DIR).mkdir, parents=True, exist_ok=True)
                dirs.append(d / WEEK_BARS_DIR)
            except OSError as e:
                res["error"] = f"cartella non disponibile: {_short(e)}"
        if not dirs:
            raise BackupError("nessuna cartella di destinazione disponibile")
        staged = dirs[0] / (name + files.PARTIAL_SUFFIX)
        await runner.dump_table(table, staged)
        res["size_bytes"] = (await asyncio.to_thread(staged.stat)).st_size
        digest = await asyncio.to_thread(files.sha256_file, staged)
        copied = 0
        for d in sorted(dirs, key=lambda x: x == dirs[0]):  # the staging folder last
            try:
                target = await asyncio.to_thread(_copy_into, staged, d, name)
                await asyncio.to_thread(files.write_sidecar, target, digest)
                res["deleted"] += await asyncio.to_thread(files.keep_newest_dumps, d, WEEK_BARS_KEEP)
                copied += 1
            except OSError as e:
                res["error"] = _short(e)
        res["status"] = OK if copied == len(cfg.dirs) else PARTIAL if copied else FAILED
    except Exception as e:  # recorded and alerted, never raised
        log.exception("weekly minute bars copy of %s failed", table)
        res["error"] = _short(e)
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                log.warning("cannot remove %s", staged)
    log.info("weekly minute bars copy %s: %s (%s bytes) %s", name, res["status"], res["size_bytes"],
             res["error"] or "")
    async with sm() as session, session.begin():
        state = await load_state(session)
        state["last_week_bars"] = res
        state.update(mark or {})
        await save_state(session, state)
        if res["status"] != OK:
            await enqueue(session, source="system:sorv", category="system", level="warning",
                          text=(f"💾 Copia settimanale delle candele al minuto "
                                f"{'parziale' if res['status'] == PARTIAL else 'non riuscita'}: "
                                f"{table} ({res['error'] or res['status']})")[:3800])
    return res


def last_monthly(now: datetime, tz: str, at: time) -> datetime:
    """The most recent 1st-of-the-month at `at` (local), at or before `now`, in UTC."""
    zone = ZoneInfo(tz)
    local = now.astimezone(zone)
    cand = datetime.combine(local.date().replace(day=1), at, tzinfo=zone)
    if cand > local:
        prev = (local.date().replace(day=1) - timedelta(days=1)).replace(day=1)
        cand = datetime.combine(prev, at, tzinfo=zone)
    return cand.astimezone(UTC)


# -- schedule ---------------------------------------------------------------------------

def last_occurrence(now: datetime, tz: str, at: time, weekday: int | None = None) -> datetime:
    """The most recent scheduled instant at or before `now` (daily, or on `weekday`,
    0 = Monday), in UTC; DST aware."""
    zone = ZoneInfo(tz)
    local = now.astimezone(zone)
    day = local.date()
    for _ in range(8):
        cand = datetime.combine(day, at, tzinfo=zone)
        if cand <= local and (weekday is None or day.weekday() == weekday):
            return cand.astimezone(UTC)
        day -= timedelta(days=1)
    raise AssertionError("unreachable")


def is_due(handled: str | None, now: datetime, tz: str, at: time,
           weekday: int | None = None) -> tuple[bool, str]:
    """(due, occurrence): due when the latest occurrence was not handled yet (a missed
    one, e.g. the PC was off, runs at the next start)."""
    occ = last_occurrence(now, tz, at, weekday).isoformat()
    return (handled is None or handled < occ), occ


async def tick(sm: async_sessionmaker[AsyncSession], runner: Runner, cfg: BackupConfig, *,
               now: datetime | None = None, paperclip: PaperclipRunner | None = None
               ) -> list[str]:
    """One pass of the service: the scheduled backup, a portal request, the scheduled
    restore test, the monthly ticks and bars copies. Returns what ran."""
    now = now or datetime.now(UTC)
    async with sm() as session:
        state = await load_state(session)
        req = await load_request(session)
    ran = []
    backup_due, b_occ = is_due(state.get("scheduled_backup_for"), now, cfg.tz, BACKUP_AT)
    restore_due, r_occ = is_due(state.get("scheduled_restore_for"), now, cfg.tz, RESTORE_AT,
                                RESTORE_WEEKDAY)
    if backup_due or req:
        await run_backup(sm, runner, cfg, now=now,
                         trigger="programmato" if backup_due else "manuale",
                         mark={"scheduled_backup_for": b_occ} if backup_due else None,
                         clear_request=None if (req and req.get("restore_test")) else req,
                         paperclip=paperclip)
        ran.append("backup")
    if restore_due or (req and req.get("restore_test")):
        await run_restore_test(sm, runner, cfg, now=now,
                               trigger="programmato" if restore_due else "manuale",
                               mark={"scheduled_restore_for": r_occ} if restore_due else None,
                               clear_request=req if (req and req.get("restore_test")) else None)
        ran.append("restore_test")
    t_occ = last_monthly(now, cfg.tz, TICKS_AT).isoformat()
    due = state.get("scheduled_ticks_for") is None or state["scheduled_ticks_for"] < t_occ
    if due and await run_ticks_dump(sm, runner, cfg, now=now, mark={"scheduled_ticks_for": t_occ}):
        ran.append("ticks")
    async with sm() as session:  # the runs above changed it
        state = await load_state(session)
    b_due, b_occ = bars_due(state, now, cfg.tz)
    if b_due:
        await run_bars_dump(sm, runner, cfg, now=now, mark={"scheduled_bars_for": b_occ})
        ran.append("bars")
        async with sm() as session:
            state = await load_state(session)
    w_due, w_occ = is_due(state.get("scheduled_week_bars_for"), now, cfg.tz, WEEK_BARS_AT, WEEK_BARS_WEEKDAY)
    if w_due and await run_week_bars_dump(sm, runner, cfg, now=now, mark={"scheduled_week_bars_for": w_occ}):
        ran.append("bars_settimana")
        async with sm() as session:
            state = await load_state(session)
    p_due, p_occ = is_due(state.get("scheduled_ticks_prune_for"), now, cfg.tz, TICKS_PRUNE_AT)
    if p_due:
        out = await run_ticks_prune(sm, runner, cfg, now=now, mark={"scheduled_ticks_prune_for": p_occ})
        if out.get("dropped") or out.get("skipped") or out.get("error"):
            ran.append("ticks_prune")
    return ran
