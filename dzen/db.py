import sqlite3
from datetime import UTC, datetime
from pathlib import Path


def connect(home: Path) -> sqlite3.Connection:
    home.mkdir(exist_ok=True, parents=True)
    path = home / "editor.sqlite3"
    scripts = sorted(Path(__file__).with_name("migrations").glob("*.sql"))
    if path.is_file() and path.stat().st_size:
        previous = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            if previous.execute("PRAGMA user_version").fetchone()[0] < len(scripts):
                backup(previous, home)
        finally:
            previous.close()
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    try:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("PRAGMA user_version").fetchone()[0]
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
            db.execute(f"PRAGMA user_version={version}")
        db.commit()
    except Exception:
        db.close()
        raise
    return db


def backup(db: sqlite3.Connection, home: Path) -> Path:
    folder = home / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f.sqlite3")
    snapshot = sqlite3.connect(target)
    try:
        db.backup(snapshot)
        if snapshot.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Копия повреждена")
    finally:
        snapshot.close()
    return target
