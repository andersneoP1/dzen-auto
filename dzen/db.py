import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

MODULE = Path(__file__).parent


def versions(db: sqlite3.Connection) -> tuple[int, int]:
    core = db.execute("PRAGMA user_version").fetchone()[0]
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='automation_schema'").fetchone():
        return core, 0
    applied = [r[0] for r in db.execute("SELECT version FROM automation_schema ORDER BY version")]
    if applied != list(range(1, len(applied) + 1)):
        raise RuntimeError("Нарушена история миграций автоматизации")
    return core, len(applied)


def migrate(db: sqlite3.Connection, scripts: list[Path], current: int, *, core: bool) -> None:
    if current > len(scripts):
        raise RuntimeError("Новая версия БД")
    for version, path in enumerate(scripts, 1):
        if int(path.stem) != version:
            raise RuntimeError("Нарушена нумерация миграций")
        if version <= current:
            continue
        statement = ""
        for line in path.read_text(encoding="utf-8").splitlines(True):
            statement += line
            if sqlite3.complete_statement(statement):
                db.execute(statement)
                statement = ""
        if statement.strip():
            raise RuntimeError("Незаконченная миграция")
        if core:
            db.execute(f"PRAGMA user_version={version}")
        else:
            db.execute("INSERT INTO automation_schema(version) VALUES(?)", (version,))


def connect(home: Path) -> sqlite3.Connection:
    home.mkdir(exist_ok=True, parents=True)
    path = home / "editor.sqlite3"
    scripts = sorted((MODULE / "migrations").glob("*.sql"))
    extra = sorted((MODULE / "automation" / "migrations").glob("*.sql"))
    target = len(scripts), len(extra)
    if path.is_file() and path.stat().st_size:
        previous = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            current = versions(previous)
            if any(a > b for a, b in zip(current, target, strict=True)):
                raise RuntimeError("Новая версия БД")
            if current != target:
                backup(previous, home)
        finally:
            previous.close()
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        core, automation = versions(db)
        migrate(db, scripts, core, core=True)
        migrate(db, extra, automation, core=False)
        db.commit()
    except Exception:
        db.close()
        raise
    return db


def backup(db: sqlite3.Connection, home: Path) -> Path:
    if db.in_transaction:
        raise RuntimeError("Сначала завершите транзакцию")
    folder = home / "backups"
    folder.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    target = folder / f"{stamp}-{uuid4().hex[:8]}.sqlite3"
    temp = target.with_suffix(".partial")
    try:
        snapshot = sqlite3.connect(temp)
        try:
            db.backup(snapshot)
            if snapshot.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Копия повреждена")
            if snapshot.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("Нарушены связи в копии")
        finally:
            snapshot.close()
        temp.rename(target)
    finally:
        temp.unlink(missing_ok=True)
    return target
