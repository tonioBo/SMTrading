"""Automatic backups, pure parts: names, sha256 sidecars, retention (30 daily + 12
monthly; 3 monthly bars copies), BACKUP_DIRS with spaces, the config bundle without secrets,
what the nightly dump leaves out, the schedule and the «Backup» section of «Salute del sistema»."""

import hashlib
import subprocess
import tarfile
from datetime import UTC, datetime, time, timedelta

import pytest

from smtrading.admin.system_health import backup_section
from smtrading.backup import files
from smtrading.backup.service import (
    BACKUP_AT,
    RESTORE_AT,
    RESTORE_WEEKDAY,
    is_due,
    last_occurrence,
)

TZ = "Europe/Rome"


# -- names ------------------------------------------------------------------------------

def test_names_use_the_local_time():
    now = datetime(2026, 11, 21, 2, 30, tzinfo=UTC)  # 03:30 in Rome (CET)
    st = files.stamp(now, TZ)
    assert st == "20261121-0330"
    assert files.dump_name(st) == "smtrading-20261121-0330.dump"
    assert files.config_name(st) == "smtrading-20261121-0330-config.tar.gz"
    assert files.sidecar_name("smtrading-20261121-0330.dump") == \
        "smtrading-20261121-0330.dump.sha256"
    summer = datetime(2026, 7, 1, 1, 30, tzinfo=UTC)  # CEST
    assert files.stamp(summer, TZ) == "20260701-0330"


@pytest.mark.parametrize("name,ok", [
    ("smtrading-20261121-0330.dump", True),
    ("smtrading-20261121-0330.dump.sha256", True),
    ("smtrading-20261121-0330-config.tar.gz", True),
    ("smtrading-20261121-0330-config.tar.gz.sha256", True),
    ("smtrading-2026-11-21.sql.gz", False),
    ("smtrading-20261121-0330.dump.partial", False),
    ("smtrading-20261341-0330.dump", False),  # not a date
    ("other-20261121-0330.dump", False),
    ("notes.txt", False),
])
def test_parse_stamp(name, ok):
    assert (files.parse_stamp(name) is not None) is ok


# -- sha256 -----------------------------------------------------------------------------

def test_sha256_sidecar_is_sha256sum_compatible(tmp_path):
    p = tmp_path / "smtrading-20261121-0330.dump"
    p.write_bytes(b"PGDMP" + b"x" * 3_000_000)
    digest = files.sha256_file(p)
    assert digest == hashlib.sha256(p.read_bytes()).hexdigest()
    side = files.write_sidecar(p, digest)
    assert side.name == "smtrading-20261121-0330.dump.sha256"
    assert side.read_text() == f"{digest}  {p.name}\n"
    assert files.read_sidecar(p) == digest and files.verify(p)
    try:
        out = subprocess.run(["sha256sum", "-c", side.name], cwd=tmp_path,
                             capture_output=True, text=True, check=False)
    except FileNotFoundError:
        pass
    else:
        assert out.returncode == 0, out.stdout + out.stderr
    p.write_bytes(b"changed")
    assert not files.verify(p)
    side.write_text("not a digest\n")
    assert files.read_sidecar(p) is None and not files.verify(p)


# -- retention --------------------------------------------------------------------------

def _daily(start: datetime, days: int, hour=3, minute=30) -> list[datetime]:
    return [(start + timedelta(days=i)).replace(hour=hour, minute=minute) for i in range(days)]


def test_retention_keeps_30_daily_and_12_monthly():
    stamps = _daily(datetime(2025, 1, 1), 500)  # 2025-01-01 .. 2026-05-15
    keep = files.select_keep(stamps)
    newest = max(stamps)
    daily = {s for s in keep if s > newest - timedelta(days=30)}
    assert len(daily) == 30 and newest in keep
    monthly = sorted(s for s in keep if s.day == 1)
    # the 1st of the 12 most recent months (2025-06 .. 2026-05)
    assert [(s.year, s.month) for s in monthly] == \
        [(2025, m) for m in range(6, 13)] + [(2026, m) for m in range(1, 6)]
    assert len(keep) == 30 + 12 - 1  # 2026-05-01 is both


def test_retention_newest_of_the_day_and_first_of_the_month():
    stamps = [datetime(2026, 11, 20, 3, 30), datetime(2026, 11, 20, 15, 2),  # manual run
              datetime(2026, 10, 2, 3, 30), datetime(2026, 10, 5, 3, 30)]  # no backup on the 1st
    keep = files.select_keep(stamps, daily=1, monthly=2)
    assert keep == {datetime(2026, 11, 20, 15, 2),  # newest of the newest day
                    datetime(2026, 11, 20, 3, 30),  # first of November
                    datetime(2026, 10, 2, 3, 30)}  # first of October


def test_retention_counts_days_with_a_backup_not_calendar_days():
    """A service stopped for months never lets the retention delete every backup."""
    old = _daily(datetime(2026, 1, 1), 40)
    keep = files.select_keep(old, daily=30, monthly=0)
    assert len(keep) == 30


def test_retention_plan_keeps_sets_whole_and_ignores_other_files():
    names = []
    for st in ("20261101-0330", "20261119-0330", "20261120-0330"):
        names += [f"smtrading-{st}.dump", f"smtrading-{st}.dump.sha256",
                  f"smtrading-{st}-config.tar.gz", f"smtrading-{st}-config.tar.gz.sha256"]
    names += ["notes.txt", "smtrading-2026-11-12.sql.gz",
              "smtrading-20261001-0330-config.tar.gz"]  # an orphan bundle: no dump
    kept, deleted = files.retention_plan(names, daily=1, monthly=1)
    assert set(kept) == {n for n in names if "20261120" in n or "20261101" in n}
    assert set(deleted) == {n for n in names if "20261119" in n} | {
        "smtrading-20261001-0330-config.tar.gz"}


def test_apply_retention_deletes_only_backup_files(tmp_path):
    for st in ("20261118-0330", "20261119-0330", "20261120-0330"):
        (tmp_path / f"smtrading-{st}.dump").write_bytes(b"d")
        (tmp_path / f"smtrading-{st}.dump.sha256").write_text("x")
    (tmp_path / "smtrading-20261117-0330.dump.partial").write_bytes(b"left over")
    (tmp_path / "mine.txt").write_text("keep me")
    deleted = files.apply_retention(tmp_path, daily=2, monthly=0)
    assert deleted == ["smtrading-20261117-0330.dump.partial", "smtrading-20261118-0330.dump",
                       "smtrading-20261118-0330.dump.sha256"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "mine.txt", "smtrading-20261119-0330.dump", "smtrading-20261119-0330.dump.sha256",
        "smtrading-20261120-0330.dump", "smtrading-20261120-0330.dump.sha256"]


# -- destinations -----------------------------------------------------------------------

ONEDRIVE = "/mnt/d/onedrive/OneDrive - SantoMagno/Founders - Founders/Backups/SMTrading"


def test_backup_dirs_with_spaces():
    raw = f" /mnt/d/Backups/SMTrading ;{ONEDRIVE};; /mnt/d/Backups/SMTrading "
    assert [str(p) for p in files.parse_dirs(raw)] == ["/mnt/d/Backups/SMTrading", ONEDRIVE]
    assert files.parse_dirs("") == [] and files.parse_dirs(None) == []


def test_inventory_in_a_folder_with_spaces(tmp_path):
    d = tmp_path / "OneDrive - SantoMagno" / "Founders - Founders" / "Backups"
    d.mkdir(parents=True)
    p = d / "smtrading-20261120-0330.dump"
    p.write_bytes(b"dump")
    files.write_sidecar(p, files.sha256_file(p))
    (d / "smtrading-20261120-0330-config.tar.gz").write_bytes(b"tar")
    (d / "smtrading-20261119-0330.dump").write_bytes(b"older, no sidecar")
    rows = files.inventory(d)
    assert [(r["name"], r["config"]) for r in rows] == [
        ("smtrading-20261120-0330.dump", True), ("smtrading-20261119-0330.dump", False)]
    assert rows[0]["sha256"] == files.sha256_file(p) and rows[1]["sha256"] is None


# -- config bundle ----------------------------------------------------------------------

@pytest.mark.parametrize("name,secret", [
    (".env", True), (".env.local", True), (".env.example", False), ("master.key", True),
    ("server.pem", True), ("id_ed25519", True), ("telegram_token.txt", True),
    ("secrets.json", True), ("docker-compose.yml", False), ("AGENTS.md", False),
])
def test_is_secret(name, secret):
    assert files.is_secret(name) is secret


def test_config_bundle_never_holds_secrets(tmp_path):
    agents = tmp_path / "agent-instructions"
    (agents / "ceo").mkdir(parents=True)
    (agents / "ceo" / "AGENTS.md").write_text("# CEO")
    (agents / ".env").write_text("SMT_MASTER_KEY=leak")
    cfg = tmp_path / "restore config"
    cfg.mkdir()
    (cfg / "docker-compose.yml").write_text("services: {}")
    (cfg / ".env.example").write_text("SMT_MASTER_KEY=")
    (cfg / ".env").write_text("SMT_MASTER_KEY=leak")
    (cfg / "web.key").write_text("leak")
    (cfg / "link.yml").symlink_to(cfg / ".env")
    target = tmp_path / "bundle.tar.gz"
    members = files.build_config_bundle(
        target, {"agent-instructions": agents, "config": cfg, "missing": tmp_path / "nope"},
        "notes")
    with tarfile.open(target) as tar:
        names = sorted(m.name for m in tar.getmembers() if m.isfile())
        assert tar.extractfile("RESTORE.txt").read() == b"notes"
        blob = b"".join(tar.extractfile(n).read() for n in names)
    assert names == sorted(members) == ["RESTORE.txt", "agent-instructions/ceo/AGENTS.md",
                                        "config/.env.example", "config/docker-compose.yml"]
    assert b"leak" not in blob


# -- schedule ---------------------------------------------------------------------------

def _rome(y, mo, d, h, mi):
    from zoneinfo import ZoneInfo

    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(TZ)).astimezone(UTC)


def test_last_occurrence_daily_and_weekly():
    now = _rome(2026, 11, 20, 3, 29)  # a Friday, before 03:30
    assert last_occurrence(now, TZ, BACKUP_AT) == _rome(2026, 11, 19, 3, 30)
    assert last_occurrence(_rome(2026, 11, 20, 3, 30), TZ, BACKUP_AT) == \
        _rome(2026, 11, 20, 3, 30)
    assert last_occurrence(now, TZ, RESTORE_AT, RESTORE_WEEKDAY) == _rome(2026, 11, 15, 4, 0)
    sunday = _rome(2026, 11, 22, 4, 0)
    assert last_occurrence(sunday, TZ, RESTORE_AT, RESTORE_WEEKDAY) == sunday


def test_is_due_once_per_occurrence_and_catches_up():
    now = _rome(2026, 11, 20, 10, 0)
    due, occ = is_due(None, now, TZ, BACKUP_AT)
    assert due and occ == _rome(2026, 11, 20, 3, 30).isoformat()  # first start: at once
    assert is_due(occ, now, TZ, BACKUP_AT) == (False, occ)
    later = _rome(2026, 11, 22, 9, 0)  # the PC was off two nights: one run
    due, occ2 = is_due(occ, later, TZ, BACKUP_AT)
    assert due and occ2 == _rome(2026, 11, 22, 3, 30).isoformat()


def test_schedule_across_dst():
    # 2026-03-29: Rome jumps from 02:00 to 03:00; 03:30 exists (CEST, 01:30 UTC)
    assert last_occurrence(_rome(2026, 3, 29, 12, 0), TZ, time(3, 30)) == \
        datetime(2026, 3, 29, 1, 30, tzinfo=UTC)


# -- «Salute del sistema» ---------------------------------------------------------------

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def _iso(delta: timedelta) -> str:
    return (NOW - delta).isoformat()


def _state(ok_age=timedelta(hours=8), last_status="ok", restore_status="ok",
           restore_age=timedelta(days=5), pc_status="ok", pc_ok_age=timedelta(hours=8),
           bars_status="ok", bars_ok_age=timedelta(days=19)):
    last_at = _iso(ok_age if last_status == "ok" else timedelta(hours=1))
    return {
        "last_bars": None if bars_status is None else {
            "kind": "bars", "status": bars_status, "name": "bars-20261101-0445.dump", "size_bytes": 2_000_000,
            "started_at": _iso(bars_ok_age if bars_status == "ok" else timedelta(hours=2)),
            "error": None if bars_status == "ok" else "pg_dump uscito con 1"},
        "last_bars_ok_at": _iso(bars_ok_age) if bars_ok_age is not None else None,
        "last_bars_ok_name": "bars-20261101-0445.dump",
        "bars_destinations": [{"dir": "/backups/local", "files": [{"size_bytes": 2_000_000}], "error": None}],
        "last_ok_at": _iso(ok_age) if ok_age is not None else None, "last_ok_name": "x.dump",
        "last_paperclip_ok_at": _iso(pc_ok_age) if pc_ok_age is not None else None,
        "last_paperclip_ok_name": "paperclip-x.dump",
        "last_backup": {"status": last_status, "started_at": last_at, "error":
                        None if last_status == "ok" else "pg_dump uscito con 1",
                        "paperclip": None if pc_status is None else {
                            "status": pc_status, "name": "paperclip-x.dump",
                            "error": None if pc_status == "ok" else "pg_dump di Paperclip uscito con 1"}},
        "last_restore_test": None if restore_status is None else {
            "status": restore_status, "finished_at": _iso(restore_age),
            "error": None if restore_status == "ok" else "nessuna riga in fills"},
        "destinations": [{"dir": "/backups/local", "files": [{}, {}], "error": None}],
    }


def test_backup_section_ok():
    s = backup_section(_state(), NOW)
    assert s["status"] == "ok" and s["reasons"] == []
    assert s["summary"].startswith("Ultimo backup 8,0 h fa")
    assert s["destinations"] == [{"dir": "/backups/local", "files": 2, "error": None}]


def test_backup_section_old_backup_is_a_problem():
    s = backup_section(_state(ok_age=timedelta(hours=27)), NOW)
    assert s["status"] == "problema" and "ultimo backup riuscito 27,0 h fa" in s["reasons"]
    s = backup_section(_state(ok_age=timedelta(hours=25)), NOW)
    assert s["status"] == "ok"
    s = backup_section({}, NOW)
    assert s["status"] == "problema"
    assert s["reasons"][0] == "nessun backup automatico riuscito registrato"


def test_backup_section_failed_run_and_restore_test_are_warnings():
    s = backup_section(_state(last_status="non riuscito"), NOW)
    assert s["status"] == "attenzione"
    assert "ultimo backup non riuscito: pg_dump uscito con 1" in s["reasons"]
    s = backup_section(_state(restore_status="non riuscito"), NOW)
    assert s["status"] == "attenzione"
    assert "prova di ripristino non riuscita: nessuna riga in fills" in s["reasons"]
    s = backup_section(_state(restore_age=timedelta(days=9)), NOW)
    assert s["status"] == "attenzione" and s["reasons"] == ["ultima prova di ripristino 216,0 h fa"]
    s = backup_section(_state(restore_status=None), NOW)
    assert s["status"] == "attenzione" and s["reasons"] == ["prova di ripristino mai eseguita"]
    # a failed run older than the last ok one is history, not a warning
    st = _state()
    st["last_backup"] = {"status": "non riuscito", "started_at": _iso(timedelta(days=2)),
                         "paperclip": {"status": "ok"}}
    assert backup_section(st, NOW)["status"] == "ok"


def test_backup_section_paperclip():
    s = backup_section(_state(), NOW)
    assert s["summary"].endswith("(con Paperclip), prova di ripristino riuscita")
    assert s["paperclip_last_ok_name"] == "paperclip-x.dump"
    # Paperclip failed tonight but was ok 8 h ago: attenzione
    s = backup_section(_state(pc_status="non riuscito"), NOW)
    assert s["status"] == "attenzione"
    assert s["reasons"] == ["ultimo backup di Paperclip non riuscito: pg_dump di Paperclip uscito con 1"]
    # never ok, or ok too long ago: problema
    s = backup_section(_state(pc_status="non riuscito", pc_ok_age=None), NOW)
    assert s["status"] == "problema"
    assert s["reasons"][0] == "nessun backup di Paperclip riuscito registrato"
    s = backup_section(_state(pc_ok_age=timedelta(hours=27)), NOW)
    assert s["status"] == "problema" and s["reasons"] == ["ultimo backup di Paperclip riuscito 27,0 h fa"]
    # not wired in the compose file, or no run since the step exists: attenzione
    s = backup_section(_state(pc_status="non configurato", pc_ok_age=None), NOW)
    assert s["status"] == "attenzione"
    assert s["reasons"] == ["backup di Paperclip non configurato (servizio paperclip-db)"]
    s = backup_section(_state(pc_status=None, pc_ok_age=None), NOW)
    assert s["status"] == "attenzione" and s["reasons"] == ["backup di Paperclip non ancora eseguito"]


# -- Paperclip --------------------------------------------------------------------------

def test_paperclip_names_share_the_set_and_its_retention():
    st = "20261121-0330"
    assert files.paperclip_name(st) == "paperclip-20261121-0330.dump"
    assert files.parse_stamp("paperclip-20261121-0330.dump.sha256") == datetime(2026, 11, 21, 3, 30)
    assert files.parse_stamp("paperclip-20261121-0330-config.tar.gz") is None
    assert files.parse_stamp("paperclip-20261121-0330.sql.gz") is None  # Paperclip's own files
    assert not files.is_smtrading_dump("paperclip-20261121-0330.dump")
    names = ["smtrading-20261120-0330.dump", "paperclip-20261120-0330.dump",
             "paperclip-20261120-0330.dump.sha256", "paperclip-20261121-0330.dump",
             "paperclip-20261119-0330.dump"]
    kept, deleted = files.retention_plan(names, daily=2, monthly=0)
    # a run whose SMTrading dump failed still keeps its Paperclip dump (a stamp with any dump)
    assert kept == ["paperclip-20261120-0330.dump", "paperclip-20261120-0330.dump.sha256",
                    "paperclip-20261121-0330.dump", "smtrading-20261120-0330.dump"]
    assert deleted == ["paperclip-20261119-0330.dump"]


def test_inventory_shows_the_paperclip_dump_of_each_run(tmp_path):
    (tmp_path / "smtrading-20261121-0330.dump").write_bytes(b"a")
    pc = tmp_path / "paperclip-20261121-0330.dump"
    pc.write_bytes(b"bb")
    files.write_sidecar(pc, files.sha256_file(pc))
    (tmp_path / "smtrading-20261120-0330.dump").write_bytes(b"c")
    rows = files.inventory(tmp_path)
    assert [r["name"] for r in rows] == ["smtrading-20261121-0330.dump", "smtrading-20261120-0330.dump"]
    assert rows[0]["paperclip"] == {"name": pc.name, "size_bytes": 2, "sha256": files.sha256_file(pc)}
    assert rows[1]["paperclip"] is None


def test_toc_tables_reads_pg_restore_list():
    from smtrading.backup.runner import toc_tables

    listing = (";\n; Archive created at 2026-12-02 22:00:00 CET\n;     dbname: paperclip\n"
               "215; 1259 16390 TABLE public agents paperclip\n"
               "4012; 0 16390 TABLE DATA public agents paperclip\n"
               "4013; 0 16402 TABLE DATA public issues paperclip\n"
               "4100; 0 0 SEQUENCE SET public issues_id_seq paperclip\n")
    assert toc_tables(listing) == {"agents", "issues"}


def test_paperclip_runner_keeps_the_password_off_the_argv(monkeypatch):
    from smtrading.backup.runner import PaperclipRunner

    monkeypatch.delenv("PAPERCLIP_DB_SOCKET_DIR", raising=False)
    assert PaperclipRunner.from_env() is None
    monkeypatch.setenv("PAPERCLIP_DB_SOCKET_DIR", "/run/paperclip-db")
    monkeypatch.setenv("PAPERCLIP_DB_PASSWORD", "s3cret")
    r = PaperclipRunner.from_env()
    assert r is not None and r.socket_dir == "/run/paperclip-db" and r.port == 54329
    assert r._env()["PGPASSWORD"] == "s3cret" and "s3cret" not in " ".join(r._conn())
    assert r._conn() == ["--no-password", "-h", "/run/paperclip-db", "-p", "54329", "-U", "paperclip"]


# -- the restore test never touches the live database -----------------------------------

@pytest.mark.parametrize("dbname", ["smtrading", "postgres", "smtrading_restore_test2"])
async def test_pg_runner_refuses_any_other_database(dbname):
    from smtrading.backup.runner import BackupError, PgRunner

    runner = PgRunner("postgresql+asyncpg://u:p@db:5432/smtrading")
    for call in (runner.restore(files.Path("x.dump"), dbname), runner.inspect(dbname),
                 runner.drop(dbname)):
        with pytest.raises(BackupError, match="database di prova non ammesso"):
            await call


def test_pg_args_keep_the_password_off_the_argv():
    from sqlalchemy.engine import make_url

    from smtrading.backup.runner import pg_args

    argv, env = pg_args(make_url("postgresql+asyncpg://u:p%40ss@db:5433/smtrading"))
    assert argv == ["--no-password", "-h", "db", "-p", "5433", "-U", "u"]
    assert env["PGPASSWORD"] == "p@ss" and "p@ss" not in " ".join(argv)


def test_backup_section_monthly_bars():
    s = backup_section(_state(), NOW)
    assert s["status"] == "ok" and s["bars_last_ok_name"] == "bars-20261101-0445.dump"
    assert s["bars_destinations"] == [{"dir": "/backups/local", "files": 1, "size_bytes": 2_000_000,
                                       "error": None}]
    assert s["bars_last"]["size_bytes"] == 2_000_000
    s = backup_section(_state(bars_status=None, bars_ok_age=None), NOW)
    assert s["status"] == "attenzione" and s["reasons"] == ["copia mensile delle candele non ancora eseguita"]
    s = backup_section(_state(bars_status="parziale"), NOW)
    assert s["status"] == "attenzione"
    assert s["reasons"] == ["ultimo backup mensile delle candele parziale: pg_dump uscito con 1"]
    s = backup_section(_state(bars_ok_age=timedelta(days=34)), NOW)
    assert s["status"] == "attenzione"
    assert s["reasons"] == ["ultima copia mensile delle candele riuscita 816,0 h fa"]
    # a failing bars copy never hides a nightly problem
    s = backup_section(_state(ok_age=timedelta(hours=27), bars_status="non riuscito", bars_ok_age=None), NOW)
    assert s["status"] == "problema"


# -- the price bars: out of the nightly dump, copied once a month ---------------------------

def test_the_nightly_dump_leaves_out_ticks_and_bars_data_only():
    from smtrading.backup.runner import EXCLUDED_DATA, bars_dump_args, dump_exclusions
    assert dump_exclusions() == ["--exclude-table-data=public.price_ticks*",
                                 "--exclude-table-data=public.bars_1m*",
                                 "--exclude-table-data=public.bars_1d*"]
    # the small storico tables stay in the nightly dump
    import fnmatch
    for keep in ("news_items", "macro_observations", "sentiment_points", "prediction_quotes",
                 "calendar_events", "macro_backfill", "price_backfill", "price_coverage", "storico_sends"):
        assert not any(fnmatch.fnmatch(f"public.{keep}", pat) for pat in EXCLUDED_DATA), keep
    for gone in ("bars_1m", "bars_1m_default", "bars_1m_y2026m11", "bars_1d", "bars_1d_y1999", "price_ticks_y2026m12"):
        assert any(fnmatch.fnmatch(f"public.{gone}", pat) for pat in EXCLUDED_DATA), gone
    args = bars_dump_args()
    assert "--data-only" in args and "--load-via-partition-root" in args and "--format=custom" in args
    assert [a for a in args if a.startswith("--table=")] == ["--table=public.bars_1m*", "--table=public.bars_1d*"]


def test_bars_names_and_retention_keep_the_three_newest():
    assert files.bars_name("20261201-0445") == "bars-20261201-0445.dump"
    assert files.parse_bars_stamp("bars-20261201-0445.dump.sha256") == datetime(2026, 12, 1, 4, 45)
    assert files.parse_bars_stamp("smtrading-20261201-0330.dump") is None
    assert files.parse_bars_stamp("bars-20261201-0445.dump.partial") is None
    assert files.parse_stamp("bars-20261201-0445.dump") is None  # never in the nightly retention
    names = []
    for m in ("0801", "0901", "1001", "1101", "1201"):
        names += [f"bars-2026{m}-0445.dump", f"bars-2026{m}-0445.dump.sha256"]
    names += ["bars-20260701-0445.dump.sha256",  # a sidecar left alone: deleted
              "price_ticks_y2026m10.dump", "notes.txt"]
    kept, deleted = files.bars_retention_plan(names)
    assert kept == ["bars-20261001-0445.dump", "bars-20261001-0445.dump.sha256",
                    "bars-20261101-0445.dump", "bars-20261101-0445.dump.sha256",
                    "bars-20261201-0445.dump", "bars-20261201-0445.dump.sha256"]
    assert deleted == ["bars-20260701-0445.dump.sha256",
                       "bars-20260801-0445.dump", "bars-20260801-0445.dump.sha256",
                       "bars-20260901-0445.dump", "bars-20260901-0445.dump.sha256"]
    # a sidecar without its dump never takes a place of the three
    k, _ = files.bars_retention_plan(["bars-20261201-0445.dump.sha256", "bars-20261101-0445.dump"], keep=1)
    assert k == ["bars-20261101-0445.dump"]


def test_apply_bars_retention_and_inventory(tmp_path):
    for m in ("0901", "1001", "1101", "1201"):
        p = tmp_path / f"bars-2026{m}-0445.dump"
        p.write_bytes(b"x" * int(m))
        files.write_sidecar(p, files.sha256_file(p))
    (tmp_path / "bars-20261202-0445.dump.partial").write_bytes(b"half")
    (tmp_path / "keep-me.txt").write_text("x")
    deleted = files.apply_bars_retention(tmp_path)
    assert deleted == ["bars-20260901-0445.dump", "bars-20260901-0445.dump.sha256",
                       "bars-20261202-0445.dump.partial"]
    inv = files.bars_inventory(tmp_path)
    assert [r["name"] for r in inv] == ["bars-20261201-0445.dump", "bars-20261101-0445.dump",
                                        "bars-20261001-0445.dump"]
    assert inv[0]["size_bytes"] == 1201 and inv[0]["sha256"] == files.sha256_file(tmp_path / inv[0]["name"])
    assert (tmp_path / "keep-me.txt").exists()
    assert files.bars_inventory(tmp_path / "missing") == []


def test_bars_due_monthly_after_deploy_and_retry_once_a_night():
    from smtrading.backup.service import bars_due
    dec4 = datetime(2026, 12, 4, 13, 0, tzinfo=UTC)
    slot = datetime(2026, 12, 1, 3, 45, tzinfo=UTC).isoformat()  # 1st of December 04:45 in Rome
    # first start after the deploy: nothing recorded, run at once
    assert bars_due({}, dec4, TZ) == (True, slot)
    ok = {"scheduled_bars_for": slot, "bars_destinations": [{"files": [{"name": "bars-x.dump"}]}],
          "last_bars": {"status": "ok", "started_at": dec4.isoformat()}}
    assert bars_due(ok, dec4, TZ) == (False, slot)
    assert bars_due(ok, datetime(2026, 12, 31, 23, 0, tzinfo=UTC), TZ)[0] is False
    jan1 = datetime(2027, 1, 1, 3, 45, tzinfo=UTC)
    assert bars_due(ok, jan1, TZ) == (True, jan1.isoformat())
    # failed: not again the same night, once after the next nightly backup (03:30), then not again
    bad = {**ok, "last_bars": {"status": "non riuscito", "started_at": dec4.isoformat()}}
    assert bars_due(bad, dec4 + timedelta(minutes=5), TZ)[0] is False
    night = datetime(2026, 12, 5, 2, 31, tzinfo=UTC)
    assert bars_due(bad, night, TZ)[0] is True
    tried = {**bad, "last_bars": {"status": "non riuscito", "started_at": night.isoformat()}}
    assert bars_due(tried, night + timedelta(hours=3), TZ)[0] is False
    # ok but the copies were removed from every folder: made again after the next nightly backup
    gone = {**ok, "bars_destinations": [{"files": []}]}
    assert bars_due(gone, dec4, TZ)[0] is False and bars_due(gone, night, TZ)[0] is True


def test_keep_newest_dumps_keeps_the_newest_with_their_sidecars(tmp_path):
    """Review 15/12, `bars_settimana/`: names sort in time; older dumps, orphan sidecars and partials go."""
    for n in ("bars_1m_y2026m11-20261125-0500.dump", "bars_1m_y2026m11-20261125-0500.dump.sha256",
              "bars_1m_y2026m12-20261202-0500.dump", "bars_1m_y2026m12-20261202-0500.dump.sha256",
              "bars_1m_y2026m12-20261209-0500.dump", "bars_1m_y2026m12-20261209-0500.dump.sha256",
              "bars_1m_y2026m10-20261028-0500.dump.sha256", "bars_1m_y2026m12-20261216-0500.dump.partial",
              "note.txt"):
        (tmp_path / n).write_text("x")
    deleted = files.keep_newest_dumps(tmp_path, 2)
    assert deleted == ["bars_1m_y2026m10-20261028-0500.dump.sha256", "bars_1m_y2026m11-20261125-0500.dump",
                       "bars_1m_y2026m11-20261125-0500.dump.sha256", "bars_1m_y2026m12-20261216-0500.dump.partial"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "bars_1m_y2026m12-20261202-0500.dump", "bars_1m_y2026m12-20261202-0500.dump.sha256",
        "bars_1m_y2026m12-20261209-0500.dump", "bars_1m_y2026m12-20261209-0500.dump.sha256", "note.txt"]
