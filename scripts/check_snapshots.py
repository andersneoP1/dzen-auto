"""Открываем снимки, созданные самим старым кодом в изолированных каталогах."""

import io
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from dzen.automation.editions import get
from dzen.config import ROOT, Settings
from dzen.db import connect, versions
from dzen.pipeline import demo
from dzen.publishing import assemble
from dzen.runtime.snapshots import DB, check, inventory, readonly, restore, snapshot

SOURCES = {
    "checkpoint-007.1": ("7c977c723dbb3e41dcc3ace55171321804cdbe49", (9, 0)),
    "checkpoint-007.2": ("54f4f9195c36a5e7fa9276f6c8b6bb458aaf819c", (13, 0)),
    "checkpoint-010.1-dev": ("dca0966795bdfd1be5202391d7b1becbed2e9bb7", (9, 5)),
}

# Извлекаем только отслеживаемый пакет dzen проверенного коммита, без окружения владельца.
CREATE = """
import sys, socket
from contextlib import closing
from pathlib import Path
def offline(*args, **kwargs):
    raise AssertionError("network disabled")
socket.getaddrinfo=offline
socket.socket.connect=offline
sys.path.insert(0,str(Path.cwd()))
from dzen.config import Settings
from dzen.db import connect
from dzen.pipeline import demo
from dzen.queue import enqueue
cfg=Settings(Path.cwd()/"sample",demo=True)
with closing(connect(cfg.home)) as db:
    demo(db,cfg)
    enqueue(db,"check","saved-job",{},123)
    with db:
        db.execute("INSERT INTO usage(provider,model,task,started,outcome,tokens,cooldown) VALUES('fixture','sample','review',42,'429',101,9876)")
        if sys.argv[1]=="checkpoint-007.2":
            db.execute("UPDATE usage SET scope='007.2'")
            db.execute("INSERT INTO trials VALUES('sample','digest','route','{}')")
            db.execute("INSERT INTO visual_checks(digest,article_hash,model,matched,artifacts) SELECT i.digest,a.approved_hash,'fixture',1,0 FROM assets i JOIN articles a ON i.article_id=a.id")
            db.execute("INSERT INTO editorial_edits(article_id,revision,previous_draft,edited_hash,contributor) VALUES(1,0,'{}','sample','fixture')")
            db.execute("INSERT INTO rejected_editions(article_id,last_revision,snapshot,new_brief) VALUES(2,1,'{}','fixture')")
    if sys.argv[1]=="checkpoint-010.1-dev":
        from dzen.automation.editions import prepare,decide
        from dzen.automation.releases import dispatch,schedule_release
        prepare(db,cfg,1)
        decide(db,cfg,1,1,True,"fixture approval for simulation")
        schedule_release(db,cfg,1,2,1234567,at=1234567)
        dispatch(db,cfg,1,3,test=True,at=1234567)
        prepare(db,cfg,2)
"""

REJECT = """
import sys
from contextlib import closing
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from dzen.db import connect
try:
    with closing(connect(Path.cwd()/"sample")):
        raise AssertionError("old package accepted newer schema")
except RuntimeError as err:
    assert "БД" in str(err)
"""


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT)


def old_run(root: Path, tag: str, script: str) -> None:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"SYSTEMROOT", "TEMP", "TMP", "PATH", "WINDIR", "LANG", "LC_ALL"}
    }
    subprocess.run(
        [sys.executable, "-I", "-X", "utf8", "-c", script, tag],
        cwd=root,
        env=env,
        check=True,
        timeout=90,
    )


def compare(
    original: sqlite3.Connection, other: sqlite3.Connection, *, restored: bool = False
) -> None:
    """Сверяем каждое поле исходной версии. Миграция может добавить столбцы и таблицы."""
    for (name,) in original.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ):
        if restored and name in ("control", "telegram_panel", "notifications"):
            continue
        if not name.replace("_", "").isalnum():
            raise ValueError("Неожиданное имя таблицы")
        columns = ",".join(
            '"' + str(r[1]) + '"' for r in original.execute(f"PRAGMA table_info({name})")
        )
        if name == "automation_schema":
            sql = f"SELECT {columns} FROM {name} WHERE version<={versions(original)[1]} ORDER BY rowid"
        else:
            sql = f"SELECT {columns} FROM {name} ORDER BY rowid"
        assert list(map(tuple, original.execute(sql))) == list(map(tuple, other.execute(sql))), name


def old_snapshot(temp: Path, tag: str, target: tuple[int, int]) -> None:
    sha, pre = SOURCES[tag]
    if git("rev-parse", "--verify", tag + "^{commit}").decode().strip() != sha:
        raise RuntimeError(f"Отсутствует исходный тег {tag} на ожидаемом коммите")
    stub = temp / tag
    stub.mkdir()
    with ZipFile(io.BytesIO(git("archive", "--format=zip", sha, "dzen"))) as archive:
        archive.extractall(stub)
    for folder in ("migrations", "automation/migrations"):
        for sql in (stub / "dzen" / folder).glob("*.sql"):
            assert sql.read_bytes() == (ROOT / "dzen" / folder / sql.name).read_bytes(), sql.name
    old_run(stub, tag, CREATE)
    home = stub / "sample"
    saved = snapshot(home)
    with closing(readonly(saved / DB)) as before:
        assert versions(before) == pre and len(inventory(before)) == 6
        with closing(connect(home)) as upgraded:
            assert versions(upgraded) == target
            compare(before, upgraded)
            check(upgraded)
            hashes = [
                assemble(upgraded, Settings(home, demo=True), i).fingerprint for i in (1, 2, 3)
            ]
            if pre[1]:
                assert get(upgraded, 1)["state"] == "simulated"
                assert get(upgraded, 2)["state"] == "reviewed"
            assert upgraded.execute("SELECT purpose FROM usage").fetchone()[0] == "legacy"
        (copy,) = (home / "backups").glob("*.sqlite3")
        with closing(readonly(copy)) as backup:
            check(backup)
            assert versions(backup) == pre
            compare(before, backup)
        with closing(connect(home)) as repeated:
            demo(repeated, Settings(home, demo=True))
            compare(before, repeated)
            assert versions(repeated) == target
            assert list((home / "backups").glob("*.sqlite3")) == [copy]
        dest = restore(saved, stub / "restored")
        with closing(connect(dest)) as restored:
            check(restored)
            compare(before, restored, restored=True)
            assert versions(restored) == target
            assert restored.execute("SELECT mode FROM control").fetchone()[0] == "paused"
            assert [
                assemble(restored, Settings(dest, demo=True), i).fingerprint for i in (1, 2, 3)
            ] == hashes
        old_run(stub, tag, REJECT)
        with closing(readonly(home / DB)) as current:
            compare(before, current)
            assert versions(current) == target
    print(
        f"{tag} · {pre} → {target} · 3 комплекта, 6 файлов · снимки, повтор, отказ старого ядра OK"
    )
