"""Automatic backups against a real database, with a fake runner (no real pg_dump): the
run record in `app_settings`, the destinations (one with spaces, one created at run
time), the Telegram alert of a failed run, the restore test, the schedule,
`GET /api/backups`, `POST /api/backups/run` and the «Backup» section of
«Salute del sistema»."""
# ruff: noqa: F811  (the `admin` fixture of test_admin_telegram, imported then requested)

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from test_admin_telegram import admin  # noqa: F401  (the fixture)

from smtrading.admin import routes_system_health
from smtrading.admin.auth import hash_password
from smtrading.admin.models import AdminUser
from smtrading.agents.models import McpAuditLog
from smtrading.backup import files, service
from smtrading.backup.runner import PAPERCLIP_TABLES, RESTORE_DB, BackupError
from smtrading.telegram.models import TelegramOutbox

BACKEND_DIR = Path(__file__).resolve().parents[2]
INI = BACKEND_DIR / "alembic.ini"
NOW = datetime(2026, 11, 21, 2, 30, tzinfo=UTC)  # 03:30 in Rome
PAYLOAD = b"PGDMP-fake-" + b"x" * 100_000
BARS_PAYLOAD = b"PGDMP-bars-" + b"z" * 300_000


class FakeRunner:
    def __init__(self, *, dump_error: str | None = None, versions: list[str] | None = None,
                 counts: dict[str, int] | None = None, bars_error: str | None = None) -> None:
        self.dump_error, self.versions, self.bars_error = dump_error, versions, bars_error
        self.counts = counts if counts is not None else {"portfolios": 2, "orders": 5, "fills": 3}
        self.dumps: list[Path] = []
        self.restored: list[tuple[str, str]] = []
        self.dropped: list[str] = []
        self.list_error: str | None = None

    async def dump(self, target: Path) -> None:
        if self.dump_error:
            raise BackupError(self.dump_error)
        self.dumps.append(target)
        target.write_bytes(PAYLOAD)

    async def restore(self, dump: Path, dbname: str) -> None:
        assert dump.read_bytes() == PAYLOAD
        self.restored.append((dump.name, dbname))

    async def inspect(self, dbname: str) -> dict:
        heads = service.alembic_heads(INI)
        return {"alembic_versions": self.versions if self.versions is not None else heads,
                "counts": self.counts}

    async def drop(self, dbname: str) -> None:
        self.dropped.append(dbname)

    async def dump_table(self, table: str, target: Path) -> None:
        if self.dump_error:
            raise BackupError(self.dump_error)
        self.dumps.append(target)
        target.write_bytes(PAYLOAD)

    async def dump_bars(self, target: Path) -> None:
        if self.bars_error or self.dump_error:
            raise BackupError(self.bars_error or self.dump_error)
        self.dumps.append(target)
        target.write_bytes(BARS_PAYLOAD)

    async def tables(self, dump: Path) -> set[str]:
        """`pg_restore --list` of a table copy: the table named by the file, when the file is a dump."""
        if self.list_error:
            raise BackupError(self.list_error)
        return {dump.name.removesuffix(files.DUMP_SUFFIX)} if dump.read_bytes() == PAYLOAD else set()


PC_PAYLOAD = b"PGDMP-paperclip-" + b"y" * 50_000


class FakePaperclip:
    """`runner.PaperclipRunner` without pg_dump: writes PC_PAYLOAD, lists the key tables."""

    def __init__(self, *, error: str | None = None, tables: set[str] | None = None) -> None:
        self.error = error
        self.tables_found = set(PAPERCLIP_TABLES) if tables is None else tables
        self.dumps: list[Path] = []

    async def dump(self, target: Path) -> None:
        if self.error:
            raise BackupError(self.error)
        self.dumps.append(target)
        target.write_bytes(PC_PAYLOAD)

    async def tables(self, dump: Path) -> set[str]:
        assert dump.read_bytes() == PC_PAYLOAD
        return self.tables_found


@pytest.fixture(autouse=True)
def _no_cache():
    routes_system_health.clear_cache()
    yield
    routes_system_health.clear_cache()


@pytest.fixture
def dests(tmp_path):
    local = tmp_path / "Backups" / "SMTrading"  # missing: created at run time
    onedrive = (tmp_path / "onedrive" / "OneDrive - SantoMagno" / "Founders - Founders"
                / "Backups" / "SMTrading")
    onedrive.parent.mkdir(parents=True)
    return local, onedrive


def _cfg(tmp_path, dirs) -> service.BackupConfig:
    agents = tmp_path / "agent-instructions" / "ceo"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "AGENTS.md").write_text("# CEO")
    conf = tmp_path / "restore-config"
    conf.mkdir(exist_ok=True)
    (conf / "docker-compose.yml").write_text("services: {}")
    (conf / ".env").write_text("SMT_MASTER_KEY=must-not-be-copied")
    raw = ";".join(str(d) for d in dirs)  # as in the compose file: `;` separated
    return service.BackupConfig(
        dirs=files.parse_dirs(raw), tz="Europe/Rome", alembic_ini=INI,
        bundle_sources={"agent-instructions": tmp_path / "agent-instructions",
                        "config": conf})


async def _outbox(sm) -> list[TelegramOutbox]:
    async with sm() as s:
        return list(await s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id)))


async def _health_backup(admin) -> dict:
    routes_system_health.clear_cache()  # cached 30 s
    r = await admin.client.get("/api/system-health")
    assert r.status_code == 200, r.text
    return r.json()["sections"]["backup"]


async def test_backup_to_two_destinations_and_restore_test(admin, tmp_path, dests):
    local, onedrive = dests
    cfg = _cfg(tmp_path, [local, onedrive])
    runner = FakeRunner()
    section = await _health_backup(admin)
    assert section["status"] == "problema" and section["label"] == "Backup"

    paperclip = FakePaperclip()
    result = await service.run_backup(admin.sm, runner, cfg, now=NOW, paperclip=paperclip)
    assert result["status"] == "ok", result
    assert result["name"] == "smtrading-20261121-0330.dump"
    assert result["size_bytes"] == len(PAYLOAD) and result["error"] is None
    pc = result["paperclip"]
    assert (pc["status"], pc["name"], pc["size_bytes"], pc["error"]) == (
        "ok", "paperclip-20261121-0330.dump", len(PC_PAYLOAD), None)
    assert pc["destinations"] == [str(onedrive), str(local)]  # the staging folder last
    assert [p.name for p in paperclip.dumps] == ["paperclip-20261121-0330.dump.partial"]
    for d in (local, onedrive):
        names = sorted(p.name for p in d.iterdir())
        assert names == ["paperclip-20261121-0330.dump", "paperclip-20261121-0330.dump.sha256",
                         "smtrading-20261121-0330-config.tar.gz",
                         "smtrading-20261121-0330-config.tar.gz.sha256",
                         "smtrading-20261121-0330.dump", "smtrading-20261121-0330.dump.sha256"]
        assert files.verify(d / "paperclip-20261121-0330.dump")
        assert files.verify(d / "smtrading-20261121-0330.dump")
        assert files.verify(d / "smtrading-20261121-0330-config.tar.gz")
        import tarfile

        with tarfile.open(d / "smtrading-20261121-0330-config.tar.gz") as tar:
            members = sorted(m.name for m in tar.getmembers() if m.isfile())
        assert members == ["RESTORE.txt", "agent-instructions/ceo/AGENTS.md",
                           "config/docker-compose.yml"]
        with tarfile.open(d / "smtrading-20261121-0330-config.tar.gz") as tar:
            notes = tar.extractfile("RESTORE.txt").read().decode()
        assert "paperclip-20261121-0330.dump" in notes
    assert await _outbox(admin.sm) == []  # no alert for an ok run

    r = await admin.client.get("/api/backups")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["last_ok_name"] == "smtrading-20261121-0330.dump"
    assert body["last_backup"]["status"] == "ok"
    assert [d["dir"] for d in body["destinations"]] == [str(local), str(onedrive)]
    assert body["destinations"][1]["files"][0]["sha256"] == result["sha256"]
    assert body["destinations"][1]["files"][0]["paperclip"]["sha256"] == pc["sha256"]
    assert body["last_backup"]["paperclip"]["status"] == "ok"
    assert body["schedule"]["backup_at"] == "03:30"
    assert body["schedule"]["restore_test_database"] == RESTORE_DB
    rows = (await admin.client.get("/api/system/backups")).json()
    assert [(x["name"], x["size_bytes"]) for x in rows] == [
        ("smtrading-20261121-0330.dump", len(PAYLOAD))]

    section = await _health_backup(admin)
    assert section["status"] == "attenzione"  # the backup is fresh, no restore test yet
    assert section["reasons"] == ["prova di ripristino mai eseguita",
                                  "copia mensile delle candele non ancora eseguita"]

    test = await service.run_restore_test(admin.sm, runner, cfg, now=NOW)
    assert test["status"] == "ok", test
    assert runner.restored == [("smtrading-20261121-0330.dump", RESTORE_DB)]
    assert runner.dropped == [RESTORE_DB, RESTORE_DB]  # a leftover first, then the test db
    assert test["checks"]["counts"] == {"portfolios": 2, "orders": 5, "fills": 3}
    section = await _health_backup(admin)
    assert section["status"] == "attenzione"  # no monthly bars copy yet
    assert section["reasons"] == ["copia mensile delle candele non ancora eseguita"]
    bars = await service.run_bars_dump(admin.sm, runner, cfg, now=NOW)
    assert bars["status"] == "ok" and bars["name"] == "bars-20261121-0330.dump"
    section = await _health_backup(admin)
    assert section["status"] == "ok", section
    assert section["bars_last_ok_name"] == "bars-20261121-0330.dump"
    assert section["last_restore_test"]["status"] == "ok"
    assert section["paperclip_last_ok_name"] == "paperclip-20261121-0330.dump"
    history = (await admin.client.get("/api/backups")).json()["history"]
    assert [h["kind"] for h in history] == ["bars", "restore_test", "backup"]


async def test_failed_backup_is_recorded_and_alerted(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    result = await service.run_backup(
        admin.sm, FakeRunner(dump_error="pg_dump uscito con 1: connection refused"), cfg,
        now=NOW)
    assert result["status"] == "non riuscito"
    assert result["error"] == "pg_dump uscito con 1: connection refused"
    for d in dests:  # no partial file is left behind
        assert [p.name for p in d.iterdir()] == []
    [msg] = await _outbox(admin.sm)
    assert (msg.category, msg.level, msg.source) == ("system", "warning", "system:sorv")
    assert msg.text == "💾 Backup non riuscito: pg_dump uscito con 1: connection refused"
    section = await _health_backup(admin)
    assert section["status"] == "problema"
    assert "ultimo backup non riuscito: pg_dump uscito con 1: connection refused" in \
        section["reasons"]


async def test_partial_backup_when_a_destination_is_unusable(admin, tmp_path, dests):
    local, _ = dests
    blocker = tmp_path / "a file"
    blocker.write_text("not a folder")
    cfg = _cfg(tmp_path, [local, blocker / "SMTrading"])
    result = await service.run_backup(admin.sm, FakeRunner(), cfg, now=NOW)
    assert result["status"] == "parziale"
    assert [d["ok"] for d in result["destinations"]] == [True, False]
    assert files.verify(local / "smtrading-20261121-0330.dump")
    [msg] = await _outbox(admin.sm)
    assert msg.text.startswith("💾 Backup parziale: smtrading-20261121-0330.dump non copiato in ")
    async with admin.sm() as s:
        state = await service.load_state(s)
    assert state["last_ok_at"] is None  # only a backup in every destination counts as ok


async def test_retention_runs_in_every_destination(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    cfg.daily, cfg.monthly = 2, 0
    for d in dests:
        d.mkdir(parents=True, exist_ok=True)
        for st in ("20261118-0330", "20261119-0330", "20261120-0330"):
            (d / f"smtrading-{st}.dump").write_bytes(b"old")
        (d / "keep-me.txt").write_text("not ours")
    result = await service.run_backup(admin.sm, FakeRunner(), cfg, now=NOW)
    assert result["status"] == "ok"
    for d, row in zip(dests, result["destinations"], strict=True):
        assert sorted(p.name for p in d.iterdir() if p.name.endswith((".dump", ".txt"))) == [
            "keep-me.txt", "smtrading-20261120-0330.dump", "smtrading-20261121-0330.dump"]
        assert "smtrading-20261118-0330.dump" in row["deleted"]


async def test_restore_test_failures(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    runner = FakeRunner()
    empty = await service.run_restore_test(admin.sm, runner, cfg, now=NOW)
    assert empty["status"] == "non riuscito" and empty["error"] == "nessun backup da provare"
    assert runner.dropped == []  # nothing was created

    await service.run_backup(admin.sm, runner, cfg, now=NOW, paperclip=FakePaperclip())
    bad = FakeRunner(versions=["0001"], counts={"portfolios": 1, "orders": 0, "fills": 0})
    result = await service.run_restore_test(admin.sm, bad, cfg, now=NOW)
    assert result["status"] == "non riuscito"
    assert result["error"].startswith("versione dello schema 0001 invece di ")
    assert result["error"].endswith("; nessuna riga in orders; nessuna riga in fills")
    assert bad.dropped == [RESTORE_DB, RESTORE_DB]  # dropped even when the test fails

    for d in dests:  # a corrupted newest dump: refused before any restore
        (d / "smtrading-20261121-0330.dump").write_bytes(b"corrupted")
    other = FakeRunner()
    result = await service.run_restore_test(admin.sm, other, cfg, now=NOW)
    assert result["error"] == "smtrading-20261121-0330.dump: impronta sha256 mancante o diversa"
    assert other.restored == []
    texts = [m.text for m in await _outbox(admin.sm)]
    assert texts[-1] == ("💾 Prova di ripristino del backup non riuscita: "
                         "smtrading-20261121-0330.dump: impronta sha256 mancante o diversa")
    section = await _health_backup(admin)
    assert section["status"] == "attenzione"
    assert section["reasons"][0] == ("prova di ripristino non riuscita: "
                                     "smtrading-20261121-0330.dump: impronta sha256 mancante "
                                     "o diversa")


async def test_paperclip_failure_is_independent_recorded_and_alerted(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    result = await service.run_backup(
        admin.sm, FakeRunner(), cfg, now=NOW,
        paperclip=FakePaperclip(error="pg_dump di Paperclip uscito con 2: connection refused"))
    assert result["status"] == "ok"  # the SMTrading dump is not held back
    assert result["paperclip"]["status"] == "non riuscito"
    for d in dests:  # no Paperclip file, not even a partial one
        assert not [p for p in d.iterdir() if p.name.startswith("paperclip-")]
    [msg] = await _outbox(admin.sm)
    assert msg.text == ("💾 Backup di Paperclip non riuscito: "
                        "pg_dump di Paperclip uscito con 2: connection refused")
    async with admin.sm() as s:
        state = await service.load_state(s)
    assert state["last_ok_name"] == "smtrading-20261121-0330.dump"
    assert state["last_paperclip_ok_at"] is None
    assert state["history"][0]["paperclip_status"] == "non riuscito"
    section = await _health_backup(admin)
    assert section["status"] == "problema"
    assert "nessun backup di Paperclip riuscito registrato" in section["reasons"]

    # and the other way round: SMTrading's pg_dump fails, Paperclip's still lands
    later = datetime(2026, 11, 22, 2, 30, tzinfo=UTC)
    result = await service.run_backup(admin.sm, FakeRunner(dump_error="boom"), cfg, now=later,
                                      paperclip=FakePaperclip())
    assert (result["status"], result["paperclip"]["status"]) == ("non riuscito", "ok")
    for d in dests:
        assert files.verify(d / "paperclip-20261122-0330.dump")


async def test_incomplete_paperclip_dump_is_refused(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    result = await service.run_backup(admin.sm, FakeRunner(), cfg, now=NOW,
                                      paperclip=FakePaperclip(tables={"agents", "companies"}))
    pc = result["paperclip"]
    assert pc["status"] == "non riuscito"
    assert pc["error"].startswith("dump di Paperclip senza le tabelle budget_policies, ")
    for d in dests:
        assert not [p for p in d.iterdir() if p.name.startswith("paperclip-")]


async def test_paperclip_not_configured(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    result = await service.run_backup(admin.sm, FakeRunner(), cfg, now=NOW)
    assert result["paperclip"]["status"] == "non configurato"
    assert await _outbox(admin.sm) == []  # shown in «Salute del sistema», no Telegram
    section = await _health_backup(admin)
    assert "backup di Paperclip non configurato (servizio paperclip-db)" in section["reasons"]


async def test_schedule_runs_once_per_occurrence(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    runner = FakeRunner()
    # first start (nothing recorded): the missed backup and restore test run at once
    paperclip = FakePaperclip()
    assert await service.tick(admin.sm, runner, cfg, now=NOW, paperclip=paperclip) == [
        "backup", "restore_test", "bars", "bars_settimana"]
    assert len(paperclip.dumps) == 1
    assert await service.tick(admin.sm, runner, cfg, now=NOW) == []
    async with admin.sm() as s:
        state = await service.load_state(s)
    assert state["last_backup"]["trigger"] == "programmato"
    assert state["scheduled_backup_for"] == NOW.isoformat()
    next_night = datetime(2026, 11, 22, 2, 30, tzinfo=UTC)  # Sunday 03:30: backup only
    assert await service.tick(admin.sm, runner, cfg, now=next_night) == ["backup"]
    sunday_4 = datetime(2026, 11, 22, 3, 0, tzinfo=UTC)
    assert await service.tick(admin.sm, runner, cfg, now=sunday_4) == ["restore_test"]


async def _viewer(admin) -> httpx.AsyncClient:
    email = "viewer-backups@example.com"
    async with admin.sm() as s:
        s.add(AdminUser(email=email, password_hash=await hash_password("pw-viewer-1"),
                        role="viewer"))
        await s.commit()
    c = httpx.AsyncClient(transport=admin.client._transport, base_url="http://test")
    r = await c.post("/api/auth/login", json={"email": email, "password": "pw-viewer-1"})
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = c.cookies["smt_csrf"]
    return c


async def test_run_endpoint_queues_a_request_served_by_the_service(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    runner = FakeRunner()
    await service.tick(admin.sm, runner, cfg, now=NOW)  # the scheduled runs are done
    viewer = await _viewer(admin)
    try:
        assert (await viewer.get("/api/backups")).status_code == 200
        assert (await viewer.post("/api/backups/run", json={})).status_code == 403
    finally:
        await viewer.aclose()

    r = await admin.client.post("/api/backups/run")
    assert r.status_code == 202, r.text
    req = r.json()["request"]
    assert req["by"] == admin.email and req["restore_test"] is False
    again = await admin.client.post("/api/backups/run", json={"restore_test": True})
    assert again.json()["request"]["requested_at"] == req["requested_at"]  # one request
    assert again.json()["request"]["restore_test"] is True
    assert (await admin.client.get("/api/backups")).json()["pending_request"]["by"] == admin.email
    async with admin.sm() as s:
        audit = list(await s.scalars(select(McpAuditLog.method)
                                     .where(McpAuditLog.method == "admin:backup.run")))
    assert len(audit) == 2

    later = datetime(2026, 11, 21, 14, 5, tzinfo=UTC)
    assert await service.tick(admin.sm, runner, cfg, now=later) == ["backup", "restore_test"]
    body = (await admin.client.get("/api/backups")).json()
    assert body["pending_request"] is None
    assert body["last_backup"]["trigger"] == "manuale"
    assert body["last_backup"]["name"] == "smtrading-20261121-1505.dump"
    assert body["last_restore_test"]["name"] == "smtrading-20261121-1505.dump"
    assert await service.tick(admin.sm, runner, cfg, now=later) == []


def test_the_nightly_dump_leaves_the_price_history_data_out():
    from smtrading.backup.runner import dump_exclusions
    assert dump_exclusions() == ["--exclude-table-data=public.price_ticks*",
                                 "--exclude-table-data=public.bars_1m*", "--exclude-table-data=public.bars_1d*"]
    assert service.last_monthly(NOW, "Europe/Rome", service.TICKS_AT) == datetime(2026, 11, 1, 3, 30, tzinfo=UTC)
    assert service.last_monthly(datetime(2026, 12, 1, 3, 0, tzinfo=UTC), "Europe/Rome",
                                service.TICKS_AT) == datetime(2026, 11, 1, 3, 30, tzinfo=UTC)


async def test_monthly_copy_of_the_closed_tick_months(admin, tmp_path, dests, monkeypatch):
    from smtrading.storico import partitions

    async def closed(session, now):
        return ["price_ticks_y2026m09", "price_ticks_y2026m10"]

    monkeypatch.setattr(partitions, "closed_tick_partitions", closed)
    cfg = _cfg(tmp_path, list(dests))
    runner = FakeRunner()
    ran = await service.tick(admin.sm, runner, cfg, now=NOW)
    assert ran == ["backup", "restore_test", "ticks", "bars", "bars_settimana"]
    for d in dests:
        for m in ("09", "10"):
            f = d / "ticks" / f"price_ticks_y2026m{m}.dump"
            assert f.read_bytes() == PAYLOAD and files.verify(f)
    async with admin.sm() as s:
        state = await service.load_state(s)
    assert [x["name"] for x in state["ticks_dumps"]] == ["price_ticks_y2026m09", "price_ticks_y2026m10"]
    assert all(x["status"] == "ok" for x in state["ticks_dumps"])
    # once per month and once per partition
    assert await service.tick(admin.sm, runner, cfg, now=NOW) == []
    dec = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
    assert (await service.run_ticks_dump(admin.sm, runner, cfg, now=dec)) == []
    # a failing copy is recorded and alerted
    monkeypatch.setattr(partitions, "closed_tick_partitions", _three)
    bad = await service.run_ticks_dump(admin.sm, FakeRunner(dump_error="disco pieno"), cfg, now=dec)
    assert [b["status"] for b in bad] == ["non riuscito"]
    assert "Copia mensile dei prezzi non riuscita" in (await _outbox(admin.sm))[-1].text


async def _three(session, now):
    return ["price_ticks_y2026m09", "price_ticks_y2026m10", "price_ticks_y2026m11"]


async def test_monthly_bars_copy_into_both_places_with_retention(admin, tmp_path, dests):
    local, onedrive = dests
    cfg = _cfg(tmp_path, [local, onedrive])
    runner = FakeRunner()
    # four earlier copies in the OneDrive folder: after tonight only the three newest stay
    (onedrive / "bars").mkdir(parents=True)
    for m in ("08", "09", "10", "11"):
        old = onedrive / "bars" / f"bars-2026{m}01-0445.dump"
        old.write_bytes(b"old")
        files.write_sidecar(old, files.sha256_file(old))
    dec1 = datetime(2026, 12, 1, 3, 45, tzinfo=UTC)  # 04:45 in Rome
    res = await service.run_bars_dump(admin.sm, runner, cfg, now=dec1)
    assert res["status"] == "ok" and res["error"] is None, res
    assert res["name"] == "bars-20261201-0445.dump" and res["size_bytes"] == len(BARS_PAYLOAD)
    assert [p.name for p in runner.dumps] == ["bars-20261201-0445.dump.partial"]
    for d in (local, onedrive):
        f = d / "bars" / "bars-20261201-0445.dump"
        assert f.read_bytes() == BARS_PAYLOAD and files.verify(f)
        assert not any(p.name.startswith("smtrading-") for p in d.iterdir())  # the nightly set is apart
    assert sorted(p.name for p in (onedrive / "bars").iterdir() if p.suffix == ".dump") == [
        "bars-20261001-0445.dump", "bars-20261101-0445.dump", "bars-20261201-0445.dump"]
    assert [d["deleted"] for d in res["destinations"]] == [
        [], ["bars-20260801-0445.dump", "bars-20260801-0445.dump.sha256",
             "bars-20260901-0445.dump", "bars-20260901-0445.dump.sha256"]]
    assert await _outbox(admin.sm) == []
    body = (await admin.client.get("/api/backups")).json()
    assert body["bars"]["last_ok_name"] == "bars-20261201-0445.dump"
    assert [len(d["files"]) for d in body["bars"]["destinations"]] == [1, 3]
    assert body["schedule"]["retention"]["bars"] == 3 and body["schedule"]["bars_at"] == "04:45"
    section = await _health_backup(admin)
    assert section["bars_last"]["status"] == "ok"
    assert [d["files"] for d in section["bars_destinations"]] == [1, 3]


async def test_failed_or_partial_bars_copy_is_alerted_and_tried_again(admin, tmp_path, dests):
    local, onedrive = dests
    cfg = _cfg(tmp_path, [local, onedrive])
    dec4 = datetime(2026, 12, 4, 13, 0, tzinfo=UTC)
    await service.tick(admin.sm, FakeRunner(), cfg, now=dec4)  # nightly, restore test and the first bars copy
    res = await service.run_bars_dump(admin.sm, FakeRunner(bars_error="pg_dump uscito con 1: disco pieno"), cfg,
                                      now=dec4)
    assert res["status"] == "non riuscito"
    assert (await _outbox(admin.sm))[-1].text == (
        "💾 Copia mensile delle candele non riuscita: pg_dump uscito con 1: disco pieno")
    section = await _health_backup(admin)
    assert section["status"] == "attenzione"
    assert "ultimo backup mensile delle candele non riuscito: pg_dump uscito con 1: disco pieno" in section["reasons"]
    # the nightly backup itself is fine and is not marked as failed
    assert section["last_backup"]["status"] == "ok"
    # not again the same day; after the next nightly backup yes, once
    assert await service.tick(admin.sm, FakeRunner(), cfg, now=dec4) == []
    night = datetime(2026, 12, 5, 2, 30, tzinfo=UTC)
    assert await service.tick(admin.sm, FakeRunner(), cfg, now=night) == ["backup", "bars"]
    assert await service.tick(admin.sm, FakeRunner(), cfg, now=night) == []
    # partial: one folder unusable
    blocked = tmp_path / "file-not-dir"
    blocked.write_text("x")
    cfg2 = _cfg(tmp_path, [local, blocked])
    res = await service.run_bars_dump(admin.sm, FakeRunner(), cfg2, now=night)
    assert res["status"] == "parziale"
    assert (await _outbox(admin.sm))[-1].text.startswith(
        "💾 Copia mensile delle candele parziale: bars-20261205-0330.dump non copiata in ")


# -- review 15/12: the minute bars of the current month, copied every week ------------------------------------------


async def test_weekly_copy_of_the_current_month_minute_bars(admin, tmp_path, dests, monkeypatch):
    """The monthly copy of the bars leaves up to a month of minutes uncopied (the IEX minutes cannot be downloaded
    again): every Wednesday at 05:00 the partition of `bars_1m` of the current month is copied into
    `bars_settimana/` of every destination, the newest WEEK_BARS_KEEP kept."""
    from smtrading.storico import partitions

    async def existing(session):
        return {"bars_1m_y2026m12", "bars_1m_y2026m11", "price_ticks_y2026m12"}

    monkeypatch.setattr(partitions, "existing", existing)
    local, onedrive = dests
    cfg = _cfg(tmp_path, [local, onedrive])
    (onedrive / service.WEEK_BARS_DIR).mkdir(parents=True)
    for st in ("20261125-0500", "20261202-0500"):
        old = onedrive / service.WEEK_BARS_DIR / f"bars_1m_y2026m11-{st}.dump"
        old.write_bytes(b"old")
        files.write_sidecar(old, files.sha256_file(old))
    wed = datetime(2026, 12, 16, 4, 0, tzinfo=UTC)  # Wednesday 05:00 in Rome
    runner = FakeRunner()
    res = await service.run_week_bars_dump(admin.sm, runner, cfg, now=wed)
    assert res["status"] == "ok" and res["table"] == "bars_1m_y2026m12", res
    assert res["name"] == "bars_1m_y2026m12-20261216-0500.dump"
    for d in (local, onedrive):
        f = d / service.WEEK_BARS_DIR / "bars_1m_y2026m12-20261216-0500.dump"
        assert f.read_bytes() == PAYLOAD and files.verify(f)
    assert sorted(p.name for p in (onedrive / service.WEEK_BARS_DIR).iterdir() if p.suffix == ".dump") == [
        "bars_1m_y2026m11-20261202-0500.dump", "bars_1m_y2026m12-20261216-0500.dump"]
    async with admin.sm() as s:
        assert (await service.load_state(s))["last_week_bars"]["status"] == "ok"
    # in the schedule: due at the first start, then on Wednesdays only
    assert "bars_settimana" in await service.tick(admin.sm, runner, cfg, now=wed)
    assert "bars_settimana" not in await service.tick(admin.sm, runner, cfg, now=wed)
    thu = datetime(2026, 12, 17, 4, 0, tzinfo=UTC)
    assert "bars_settimana" not in await service.tick(admin.sm, runner, cfg, now=thu)
    next_wed = datetime(2026, 12, 23, 4, 0, tzinfo=UTC)
    assert "bars_settimana" in await service.tick(admin.sm, runner, cfg, now=next_wed)


async def test_weekly_minute_bars_copy_failure_is_alerted_and_no_partition_is_no_copy(admin, tmp_path, dests,
                                                                                      monkeypatch):
    from smtrading.storico import partitions

    async def none_yet(session):
        return set()

    monkeypatch.setattr(partitions, "existing", none_yet)
    cfg = _cfg(tmp_path, list(dests))
    wed = datetime(2026, 12, 16, 4, 0, tzinfo=UTC)
    assert await service.run_week_bars_dump(admin.sm, FakeRunner(), cfg, now=wed) is None  # no partition yet

    async def existing(session):
        return {"bars_1m_y2026m12"}

    monkeypatch.setattr(partitions, "existing", existing)
    res = await service.run_week_bars_dump(admin.sm, FakeRunner(dump_error="disco pieno"), cfg, now=wed)
    assert res["status"] == "non riuscito"
    assert (await _outbox(admin.sm))[-1].text.startswith(
        "💾 Copia settimanale delle candele al minuto non riuscita: bars_1m_y2026m12")


# -- D1 (Matteo 15/12): price_ticks keeps 3 months; an older month goes only once it is verified in the backup --------

PRUNE_NOW = datetime(2026, 12, 16, 4, 30, tzinfo=UTC)  # 05:30 in Rome


async def _tick_partitions(admin, *months) -> list[str]:
    from datetime import date

    from sqlalchemy import text

    from smtrading.storico import partitions
    names = []
    async with admin.sm() as s, s.begin():
        for y, m in months:
            await s.execute(text(partitions.month_ddl("price_ticks", date(y, m, 1))))
            names.append(partitions.month_name("price_ticks", date(y, m, 1)))
    return names


async def _present(admin) -> set[str]:
    from smtrading.storico import partitions
    async with admin.sm() as s:
        return {n for n in await partitions.existing(s) if n.startswith("price_ticks_y")}


async def _drop(admin, names):
    from sqlalchemy import text
    async with admin.sm() as s, s.begin():
        for n in names:
            await s.execute(text(f"DROP TABLE IF EXISTS {n}"))


def _copied(cfg, table, payload=PAYLOAD, where=None):
    """A ticks copy of `table` in every destination (or only `where`), with its sidecar."""
    for d in where or cfg.dirs:
        f = d / service.TICKS_DIR / f"{table}{files.DUMP_SUFFIX}"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(payload)
        files.write_sidecar(f, files.sha256_file(f))


async def _record_copies(admin, *tables, status="ok"):
    async with admin.sm() as s, s.begin():
        state = await service.load_state(s)
        state["ticks_dumps"] = [{"name": t, "at": "2026-11-01T03:30:00+00:00", "size_bytes": len(PAYLOAD),
                                 "status": status, "error": None} for t in tables] + state["ticks_dumps"]
        await service.save_state(s, state)


async def test_ticks_older_than_3_months_are_dropped_only_once_verified_in_the_backup(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    for d in cfg.dirs:
        d.mkdir(parents=True, exist_ok=True)
    names = await _tick_partitions(admin, (2026, 5), (2026, 6), (2026, 7), (2026, 8), (2026, 9), (2026, 10))
    m05, m06, m07, m08, m09, m10 = names
    try:
        # m05: copied and verified everywhere -> dropped; m06: no copy recorded; m07: recorded, but the OneDrive
        # file differs from its sidecar; m08: recorded and in place, but the archive does not hold its data;
        # m09 and m10: inside the 3 months kept (December, November, October, September), never touched
        _copied(cfg, m05)
        _copied(cfg, m07)
        bad = cfg.dirs[1] / service.TICKS_DIR / f"{m07}{files.DUMP_SUFFIX}"
        bad.write_bytes(PAYLOAD[:-1] + b"!")
        _copied(cfg, m08, payload=b"PGDMP-other")
        _copied(cfg, m09)
        await _record_copies(admin, m05, m07, m08, m09)
        runner = FakeRunner()
        res = await service.run_ticks_prune(admin.sm, runner, cfg, now=PRUNE_NOW)
        assert res["dropped"] == [m05]
        assert [x["name"] for x in res["skipped"]] == [m06, m07, m08]
        reasons = {x["name"]: x["reason"] for x in res["skipped"]}
        assert "nessuna copia riuscita registrata" in reasons[m06]
        assert "non corrisponde" in reasons[m07] and "onedrive" in reasons[m07].lower()
        assert "non contiene i dati" in reasons[m08]
        present = await _present(admin)
        assert m05 not in present and {m06, m07, m08, m09, m10} <= present
        async with admin.sm() as s:
            state = await service.load_state(s)
        assert state["last_ticks_prune"]["dropped"] == [m05] and len(state["last_ticks_prune"]["skipped"]) == 3
        msgs = [o.text for o in await _outbox(admin.sm)]
        assert any("non tolti" in t and m06 in t for t in msgs)
        n_msgs = len(msgs)
        # the same skipped months the next night: no new message (the health page keeps saying it)
        res2 = await service.run_ticks_prune(admin.sm, runner, cfg, now=PRUNE_NOW)
        assert res2["dropped"] == [] and len(res2["skipped"]) == 3
        assert len(await _outbox(admin.sm)) == n_msgs
        health = await _health_backup(admin)
        assert any("price_ticks" in r and "non tolti" in r for r in health["reasons"])
        # fixed: the copy of m07 is good again and m08's archive is right -> both dropped, m06 still waits
        _copied(cfg, m07)
        _copied(cfg, m08)
        res3 = await service.run_ticks_prune(admin.sm, runner, cfg, now=PRUNE_NOW)
        assert res3["dropped"] == [m07, m08] and [x["name"] for x in res3["skipped"]] == [m06]
    finally:
        await _drop(admin, names)


async def test_ticks_prune_drops_nothing_when_a_destination_or_the_listing_is_missing(admin, tmp_path, dests):
    cfg = _cfg(tmp_path, list(dests))
    [m05] = await _tick_partitions(admin, (2026, 5))
    try:
        _copied(cfg, m05, where=[cfg.dirs[0]])  # only in the local folder
        await _record_copies(admin, m05)
        res = await service.run_ticks_prune(admin.sm, FakeRunner(), cfg, now=PRUNE_NOW)
        assert res["dropped"] == [] and "manca" in res["skipped"][0]["reason"]
        _copied(cfg, m05)
        broken = FakeRunner()
        broken.list_error = "pg_restore non disponibile"
        res = await service.run_ticks_prune(admin.sm, broken, cfg, now=PRUNE_NOW)
        assert res["dropped"] == [] and "pg_restore non disponibile" in res["skipped"][0]["reason"]
        assert m05 in await _present(admin)
        no_dirs = service.BackupConfig(dirs=[], tz="Europe/Rome", alembic_ini=INI)
        res = await service.run_ticks_prune(admin.sm, FakeRunner(), no_dirs, now=PRUNE_NOW)
        assert res["dropped"] == [] and m05 in await _present(admin)
    finally:
        await _drop(admin, [m05])


async def test_ticks_prune_runs_once_a_night_from_the_service_tick(admin, tmp_path, dests, monkeypatch):
    cfg = _cfg(tmp_path, list(dests))
    calls = []

    async def prune(sm, runner, cfg, *, now=None, mark=None):
        calls.append((now, mark))
        async with sm() as s, s.begin():
            state = await service.load_state(s)
            state.update(mark or {})
            await service.save_state(s, state)
        return {"dropped": [], "skipped": []}

    monkeypatch.setattr(service, "run_ticks_prune", prune)
    await service.tick(admin.sm, FakeRunner(), cfg, now=PRUNE_NOW)
    await service.tick(admin.sm, FakeRunner(), cfg, now=PRUNE_NOW)
    assert len(calls) == 1
    assert calls[0][1] == {"scheduled_ticks_prune_for": datetime(2026, 12, 16, 4, 15, tzinfo=UTC).isoformat()}
