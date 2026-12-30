import asyncio
import json
import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection

import pytest

from dzen.automation.editions import prepare
from dzen.automation.settings import control, setting
from dzen.automation.worker import step
from dzen.config import ROOT, Settings
from dzen.db import connect, versions
from dzen.pipeline import demo
from dzen.queue import Blocked, claim, enqueue
from dzen.runtime.__main__ import recovery_folder
from dzen.runtime.autorun import command
from dzen.runtime.diagnostics import health
from dzen.runtime.host import Host, child_step, logger, maintenance
from dzen.runtime.instance import Instance, active, read_json, request_stop, write_json
from dzen.runtime.snapshots import DB, restore, snapshot


def test_wal_restore_into_new_home(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    original = prepare(db, cfg, 1)
    setting(db, cfg, 1, "mode", "running")
    assert enqueue(db, "check", "persist", {})
    saved = snapshot(tmp_path)
    assert (saved / "snapshot.json").is_file()
    assert len(list((saved / "media").glob("*.webp"))) == 6
    assert enqueue(db, "check", "later", {})
    with pytest.raises(Blocked):
        restore(saved, tmp_path)
    with pytest.raises(Blocked, match="Демонстрационные"):
        restore(saved, tmp_path / "bad", live=True)
    destination = restore(saved, tmp_path / "restored")
    with closing(connect(destination)) as restored:
        assert restored.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert control(restored)["mode"] == "paused"
        assert prepare(restored, Settings(destination, demo=True), 1) == original
    assert control(db)["mode"] == "running"
    assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
    assert health(Settings(destination, demo=True), True)["ok"]
    first = next((saved / "media").glob("*.webp"))
    first.write_bytes(b"bad")
    with pytest.raises(Blocked, match="повреждено"):
        restore(saved, tmp_path / "broken")
    assert not (tmp_path / "broken").exists()
    (saved / DB).write_bytes(b"bad")
    with pytest.raises(Blocked, match="сумма"):
        restore(saved, tmp_path / "broken")


@pytest.mark.parametrize("invalid", [None, "[]", "{", '{"sha256":1}', "schema", "images"])
def test_failed_manifest_keeps_destination_empty(
    db: Connection, tmp_path: Path, invalid: str | None
) -> None:
    saved = snapshot(tmp_path)
    path = saved / "snapshot.json"
    if invalid is None:
        path.unlink()
    elif invalid in ("schema", "images"):
        data = json.loads(path.read_text(encoding="utf-8"))
        data[invalid] = 999
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        path.write_text(invalid, encoding="utf-8")
    with pytest.raises(Blocked):
        restore(saved, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_old_core_and_extension_migrations(tmp_path: Path) -> None:
    home = tmp_path / "source"
    home.mkdir()
    with closing(sqlite3.connect(home / DB)) as raw:
        for i, path in enumerate(sorted((ROOT / "dzen/migrations").glob("*.sql"))[:9], 1):
            raw.executescript(path.read_text(encoding="utf-8"))
            raw.execute(f"PRAGMA user_version={i}")
        raw.execute(
            "INSERT INTO jobs(unique_key,kind,payload,state,due) VALUES('key','check','{}','ready',1)"
        )
        raw.commit()
    with closing(connect(home)) as upgraded:
        assert versions(upgraded)[1] >= 3
        assert upgraded.execute("SELECT unique_key FROM jobs").fetchone()[0] == "key"
    (previous,) = (home / "backups").glob("*.sqlite3")
    with closing(sqlite3.connect(previous)) as original:
        assert versions(original) == (9, 0)
    folder = restore(previous, tmp_path / "other", live=True)
    with closing(connect(folder)) as db:
        assert versions(db)[1] >= 3
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        with db:
            db.execute("INSERT INTO automation_schema VALUES(999,0)")
    with pytest.raises(RuntimeError):
        connect(folder)


def test_locks_status_and_stale_stop(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path)
    assert not active(tmp_path)
    assert request_stop(tmp_path) is None
    with Instance(tmp_path):
        with pytest.raises(Blocked):
            with Instance(tmp_path):
                raise AssertionError
        write_json(tmp_path / "runtime.json", {"run": "one", "state": "running", "heartbeat": 10})
        assert health(cfg, at=70)["ok"]
        assert health(cfg, at=75)["state"] == "stale"
        assert request_stop(tmp_path) == "one"
        assert read_json(tmp_path / "stop.json") == {"run": "one"}
    assert not active(tmp_path)
    assert health(cfg)["state"] == "stopped"
    for invalid in ("../live", "x/y", "X:", "..", "/test"):
        with pytest.raises(Blocked):
            recovery_folder(invalid)


def test_restart_stale_leases_and_graceful_stop(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path)
    now = int(time.time())
    enqueue(db, "check", "after-crash", {})
    old = claim(db, now - 3601)
    assert old["state"] == "running"
    assert health(cfg, at=now)["expired_jobs"] == 1
    setting(db, cfg, 1, "mode", "running")
    assert step(db, cfg, at=now) == "done"
    assert health(cfg, at=now)["expired_jobs"] == 0
    assert db.execute("SELECT attempts FROM jobs WHERE unique_key='after-crash'").fetchone()[0] == 2


def test_real_child_timeout_and_recovery(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, demo=True)
    with Instance(tmp_path):
        write_json(tmp_path / "runtime.json", {"run": "controlled", "state": "running"})
        with pytest.raises(TimeoutError):
            asyncio.run(child_step(cfg, "controlled", timeout=0))
        assert not active(tmp_path, "worker")
        assert asyncio.run(child_step(cfg, "controlled")) == "paused"
        setting(db, cfg, 1, "mode", "running")
        assert asyncio.run(child_step(cfg, "controlled")) == "idle"
    assert not active(tmp_path, "worker")


def test_heartbeat_shutdown_and_maintenance(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, demo=True)
    now = int(time.time())
    maintenance(cfg, now)
    maintenance(cfg, now)
    assert len(list((tmp_path / "snapshots").glob("*/snapshot.json"))) == 1
    with Instance(tmp_path):
        write_json(tmp_path / "stop.json", {"run": "obsolete"})
        host = Host(cfg, db, logging.getLogger("test"))

        async def run() -> None:
            task = asyncio.create_task(host.serve())
            await asyncio.sleep(0.05)
            assert not task.done()
            assert request_stop(tmp_path) == host.run
            await asyncio.wait_for(task, timeout=8)

        asyncio.run(run())
    assert json.loads((tmp_path / "runtime.json").read_text())["state"] == "stopped"


def test_rotation_and_autorun_path_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = logger(tmp_path)
    try:
        log.info("x" * 515000)
        log.info("rotation")
        assert (tmp_path / "runtime.log.1").exists()
        assert "rotation" in (tmp_path / "runtime.log").read_text()
    finally:
        for handler in list(log.handlers):
            handler.close()
            log.removeHandler(handler)
    monkeypatch.chdir(tmp_path)
    root = Path("Путь с пробелами")
    for name in (".venv/Scripts/pythonw.exe", "scripts/launch_runtime.py"):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    assert command(root).count('"') == 4
    with pytest.raises(Blocked, match="длинный"):
        command(root / ("x" * 120))


def test_required_windows_entrypoints() -> None:
    for name in (
        "install",
        "first_start",
        "setup_keys",
        "start",
        "stop",
        "status",
        "setup_telegram",
        "backup",
        "diagnostics",
    ):
        script = (ROOT / f"{name}.bat").read_text(encoding="ascii")
        assert 'pushd "%~dp0"' in script and ".venv" in script
        assert "autorun" not in script and "taskkill" not in script
