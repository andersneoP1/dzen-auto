from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.assignments import SERIES, matches, pin
from dzen.config import Settings
from dzen.editorial import article, prepare, sources
from dzen.providers import Reply
from dzen.queue import Blocked
from dzen.visuals import concepts


def test_source_is_full_sentence() -> None:
    assert matches("<p>А. <b>Точный</b> текст.</p>".encode(), "Точный текст.")
    assert not matches("<p>Не совсем точный текст.</p>".encode(), "точный текст.")


def test_locked_assignments(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = Settings(tmp_path)
    visited = []
    prompts = set()
    quotes = {r["url"]: r["body"] for a in SERIES for r in a.sources}

    def download(url: str, client: httpx.Client) -> bytes:
        assert not db.in_transaction
        visited.append(url)
        return ("<html><meta charset=utf-8><p>" + quotes[url] + "</p></html>").encode()

    class Notes:
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert task == "notes" and not db.in_transaction
            return Reply("Что проверить?", "ollama", "local")

    monkeypatch.setattr("dzen.assignments.fetch", download)
    with httpx.Client() as client:
        for item in SERIES:
            tid = pin(db, cfg, item, client)
            aid = prepare(db, Notes(), item.slot, notes_only=True)
            row = article(db, aid)
            assert row["state"] == "noted" and row["format"] == item.format
            assert sources(db, tid) == item.sources
            assert pin(db, cfg, item, client) == tid
            prompts.update(b.prompt for b in concepts(dict(row) | {"draft": "{}"}))
        assert len(visited) == 10 and len(set(visited)) == 10 and len(prompts) == 10
        with db:
            db.execute(
                """INSERT INTO sources(topic_id,url,title,body,priority)
                   VALUES(1,'https://example.org/extra','Тест','Дополнение.',1)"""
            )
        assert pin(db, cfg, SERIES[0], client) == 1
        assert sources(db, 1) == SERIES[0].sources and len(visited) == 10
        with db:
            db.execute("UPDATE sources SET body='устарело' WHERE id=1")
        with pytest.raises(Blocked):
            pin(db, cfg, SERIES[0], client)


def test_change_before_ingest(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("dzen.assignments.fetch", lambda *a: b"<p>gone</p>")
    with httpx.Client() as client, pytest.raises(Blocked):
        pin(db, Settings(tmp_path), SERIES[0], client)
    assert db.execute("SELECT COUNT(*) FROM topics").fetchone()[0] == 0
