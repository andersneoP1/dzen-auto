"""Проверка совместимости SQL на двух временных базах, без объединения веток и запуска серии."""

import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from dzen.config import ROOT
from dzen.db import connect, migrate, versions

TAG = "checkpoint-007.2"
COMMIT = "54f4f9195c36a5e7fa9276f6c8b6bb458aaf819c"


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT)


def migration_set(temp: Path) -> list[Path]:
    if git("rev-parse", "--verify", TAG + "^{commit}").decode().strip() != COMMIT:
        raise RuntimeError("Нужен проверенный тег checkpoint-007.2")
    core = []
    for number in range(1, 14):
        name = f"{number:03}.sql"
        path = temp / name
        script = git("show", f"{COMMIT}:dzen/migrations/{name}")
        if (
            number <= 9
            and (ROOT / "dzen/migrations" / name).read_text(encoding="utf-8") != script.decode()
        ):
            raise RuntimeError(f"Изменилась общая миграция {number}")
        path.write_bytes(script)
        core.append(path)
    return core


def verify(home: Path, core: list[Path], *, series_first: bool) -> list[tuple]:
    home.mkdir()
    ext = sorted((ROOT / "dzen/automation/migrations").glob("*.sql"))
    path = home / "editor.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN")
            migrate(db, core[:9], 0, core=True)
            db.execute("""INSERT INTO usage(provider,model,task,started,outcome)
                       VALUES('fixture','sample','review',1,'ok')""")
            db.execute("""INSERT INTO topics(title,signature,category,score)
                        VALUES('Тест','fixture','CRM',1)""")
            db.execute("""INSERT INTO articles(topic_id,format,author,model,demo)
                        VALUES(1,'Тест','fixture','sample',1)""")
            if series_first:
                migrate(db, core, 9, core=True)
                db.execute("INSERT INTO trials VALUES('example','key','route','{}')")
            migrate(db, ext[:3], 0, core=False)
            db.execute("""INSERT INTO publications(article_id,pub_key,demo,base_hash,state,updated)
                         VALUES(1,'example',1,'digest','draft',1)""")
            db.execute(
                """INSERT INTO editions VALUES(1,1,'{}','https://example.org','digest','Тест',1)"""
            )
            migrate(db, ext, 3, core=False)
            if not series_first:
                migrate(db, core, 9, core=True)
                db.execute("INSERT INTO trials VALUES('example','key','route','{}')")
            assert versions(db) == (13, len(ext))
            assert db.execute("SELECT outcome,scope FROM usage").fetchone() == ("ok", "")
            assert db.execute("SELECT result FROM trials").fetchone() == ("{}",)
            assert db.execute("SELECT state FROM publications").fetchone() == ("draft",)
            assert db.execute("SELECT writer,writer_model FROM editions").fetchone() == (
                "fixture",
                "sample",
            )
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            schema = db.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
    # Отдельная ветка на базе 007.1 не должна открывать новую схему для записи.
    if len(list((ROOT / "dzen/migrations").glob("*.sql"))) == 9:
        before = path.read_bytes()
        try:
            with closing(connect(home)):
                raise AssertionError("Старое ядро приняло более новую базу")
        except RuntimeError as exc:
            assert "Новая версия БД" in str(exc)
        assert before == path.read_bytes() and not (home / "backups").exists()
    return schema


def main() -> None:
    if not __debug__:
        raise RuntimeError("Проверку запускают без -O")
    scratch = ROOT / "var"
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=scratch) as name:
        temp = Path(name)
        core = migration_set(temp)
        after = verify(temp / "after", core, series_first=False)
        before = verify(temp / "before", core, series_first=True)
        assert before == after
        current = len(list((ROOT / "dzen/automation/migrations").glob("*.sql")))
        print(
            f"Оба порядка · ядро 13 · расширение {current} · объектов схемы {len(after)} · данные и связи сохранены"
        )


if __name__ == "__main__":
    main()
