"""Онлайн-копия SQLite плюс файлы по реестру. Восстановление только в новый каталог."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..db import connect, versions
from ..queue import Blocked
from .instance import write_json

DB = "editor.sqlite3"


def readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file() or path.is_symlink() or not path.stat().st_size:
        raise Blocked("Нет сохранённой SQLite")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def check(db: sqlite3.Connection) -> None:
    if (
        db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise Blocked("Нарушена целостность SQLite")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
        raise Blocked("Это не база редакции")


def inventory(db: sqlite3.Connection) -> list[str]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='assets'").fetchone():
        return []
    digests = [r[0] for r in db.execute("SELECT digest FROM assets ORDER BY digest")]
    if not all(re.fullmatch(r"[a-f0-9]{64}", d) for d in digests):
        raise Blocked("Ошибочное имя изображения в базе")
    return digests


def copy_set(source: Path, media: Path, dest: Path) -> dict:
    with closing(readonly(source)) as live, closing(sqlite3.connect(dest / DB)) as snapshot:
        live.backup(snapshot)
        check(snapshot)
        # Архивная копия самодостаточна, без WAL и SHM.
        snapshot.execute("PRAGMA journal_mode=DELETE")
        digests = inventory(snapshot)
        schema = versions(snapshot)
    (dest / "media").mkdir()
    for digest in digests:
        path = media / (digest + ".webp")
        if not path.is_file() or path.is_symlink():
            raise Blocked("Не хватает зарегистрированного изображения для полной копии")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise Blocked("Изображение повреждено")
        (dest / "media" / path.name).write_bytes(data)
        if file_hash(dest / "media" / path.name) != digest:
            raise Blocked("Сверка записанного файла не пройдена")
    return {"schema": schema, "images": len(digests), "sha256": file_hash(dest / DB)}


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def snapshot(home: Path) -> Path:
    backups = home / "snapshots"
    backups.mkdir(parents=True, exist_ok=True)
    name = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    target = backups / name
    with TemporaryDirectory(dir=backups) as root:
        dest = Path(root) / "snapshot"
        dest.mkdir()
        manifest = copy_set(home / DB, home / "media", dest)
        write_json(dest / "snapshot.json", manifest)
        dest.rename(target)
    return target


def restore(source: Path, dest: Path, *, media: Path | None = None, live: bool = False) -> Path:
    if dest.exists() or dest.is_symlink():
        raise Blocked("Каталог восстановления уже существует. Выберите новый")
    metadata = None
    if source.is_dir():
        database = source / DB
        try:
            metadata = json.loads((source / "snapshot.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Blocked("Нельзя прочитать описание снимка") from exc
        if not isinstance(metadata, dict) or not database.is_file() or database.is_symlink():
            raise Blocked("Неполный снимок редакции")
        if metadata.get("sha256") != file_hash(database):
            raise Blocked("Не совпадает контрольная сумма снимка")
        media = source / "media"
    else:
        database = source
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as root:
        folder = Path(root) / "restored"
        folder.mkdir()
        copied = copy_set(database, media or database.parent / "media", folder)
        if metadata is not None and (
            metadata.get("schema") != list(copied["schema"])
            or metadata.get("images") != copied["images"]
            or metadata["sha256"] != file_hash(database)
        ):
            raise Blocked("Состав снимка расходится с описанием")
        with closing(connect(folder)) as db:
            check(db)
            if live and db.execute("SELECT 1 FROM articles WHERE demo=1").fetchone():
                raise Blocked("Демонстрационные статьи нельзя переносить в рабочий режим")
            with db:
                db.execute("""UPDATE control SET mode='paused',revision=revision+1
                       WHERE mode!='emergency'""")
                db.execute(
                    "UPDATE telegram_panel SET message=NULL,picture=NULL,action=NULL,expires=0"
                )
                db.execute(
                    "UPDATE notifications SET state='failed' WHERE state IN ('sending','ready') AND retired IS NULL"
                )
            check(db)
        folder.rename(dest)
    return dest
