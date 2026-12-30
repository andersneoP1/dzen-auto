import json
from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection
from zipfile import ZipFile

import httpx
import pytest

from dzen.assignments import SERIES, pin
from dzen.config import Settings
from dzen.queue import Blocked
from dzen.review import FOLDER, SCOPE, build
from dzen.series import run_once, settings, worker


@pytest.fixture
def pinned(tmp_path: Path, db: Connection, monkeypatch: pytest.MonkeyPatch) -> Settings:
    cfg = Settings(tmp_path, scope=SCOPE)
    refs = {ref["url"]: ref["body"] for item in SERIES for ref in item.sources}
    monkeypatch.setattr(
        "dzen.assignments.fetch",
        lambda url, client: ("<html><meta charset=utf-8><p>" + refs[url] + "</p></html>").encode(),
    )
    with httpx.Client() as client:
        for item in SERIES:
            pin(db, cfg, item, client)
    with db:
        db.execute("UPDATE articles SET state='noted'")
    return cfg


def test_only_confirmed_selected_names(tmp_path: Path) -> None:
    cfg = Settings(tmp_path, confirmed=frozenset({"openrouter", "groq"}))
    with pytest.raises(Blocked):
        settings(cfg)
    folder = tmp_path / FOLDER
    folder.mkdir()
    (folder / "setup.json").write_text('{"selected":["groq","gemini"]}', encoding="utf-8")
    selected = settings(cfg)
    assert selected.confirmed == {"groq"} and selected.scope == SCOPE
    with worker(folder), pytest.raises(Blocked), worker(folder):
        pass
    with worker(folder):
        pass


def test_unconfirmed_is_partial_no_secrets(db: Connection, pinned: Settings) -> None:
    folder = pinned.home / FOLDER
    (folder / "originals").mkdir(parents=True)
    secret = "test_private_string"
    cfg = replace(pinned, keys={"groq": secret})
    (folder / ".env").write_text(secret, encoding="utf-8")
    (folder / "private.log").write_text(secret, encoding="utf-8")
    draft = dict(
        title="Тестовый заголовок <b>только для проверки</b>",
        description="Вопрос?",
        cta="Приглашение",
        sections=[dict(heading="Проверка", steps=["Проверьте форму."])],
        evidence=[dict(url=r["url"], quote=r["body"]) for r in SERIES[0].sources],
    )
    original = folder / "originals" / (SERIES[0].slot + ".json")
    original.write_text(json.dumps(draft), encoding="utf-8")
    path, due = run_once(db, cfg)
    assert due is None and path.is_file()
    assert "&lt;b&gt;" in path.read_text(encoding="utf-8")
    zip_path = folder / (FOLDER + ".zip")
    with ZipFile(zip_path) as archive:
        assert set(archive.namelist()) == {
            "articles/01.json",
            "benchmark.json",
            "sources.json",
            "index.html",
            "report.json",
        }
        assert all(secret.encode() not in archive.read(n) for n in archive.namelist())
        report = json.loads(archive.read("report.json"))
    assert report["status"] == "PARTIAL"
    assert report["counts"] == dict(texts=1, accepted=0, images=0, sources=10)
    assert report["benchmark"]["records"] == [] and not report["usage"]
    assert db.execute("SELECT COUNT(*) FROM articles WHERE state='noted'").fetchone()[0] == 5
    initial = zip_path.read_bytes()
    for value in (secret, "test@example.org", "C:\\Users\\client", "sk-" + "a" * 32):
        draft["cta"] = value
        original.write_text(json.dumps(draft), encoding="utf-8")
        with pytest.raises(Blocked):
            build(db, cfg, reasons=[])
        assert zip_path.read_bytes() == initial
    with pytest.raises(Blocked):
        build(db, replace(cfg, demo=True), reasons=[])


def test_quota_wait_and_reopen(
    db: Connection, pinned: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = replace(pinned, keys={"groq": "test"}, confirmed=frozenset({"groq"}))
    calls = []

    def mock(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(429, headers={"retry-after": "600"})

    monkeypatch.setattr("dzen.providers.time.time", lambda: 100000)
    initial = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: initial(**(kw | {"transport": httpx.MockTransport(mock)}))
    )
    for _ in range(2):
        index, due = run_once(db, cfg)
        assert due == 100600 and index.is_file()
    assert calls == ["api.groq.com"]
    assert db.execute("SELECT count(*) FROM usage").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM trials").fetchone()[0] == 1


def test_observations_require_matching_measurements(pinned: Settings) -> None:
    import hashlib

    from dzen.editorial import encode
    from dzen.review import observations

    file = pinned.home / FOLDER / "observations.json"
    file.parent.mkdir()
    records = [{"provider": "groq", "tokens": 120}]
    digest = hashlib.sha256(encode(records).encode()).hexdigest()
    notes = {"groq": "Есть условный пример."}
    file.write_text(encode(dict(digest=digest, notes=notes)), encoding="utf-8")
    assert observations(pinned, records) == notes
    assert observations(pinned, []) == {}
    assert observations(pinned, [records[0] | {"tokens": 121}]) == {}
    for data in ({"groq": "test@example.com"}, {"unknown": "Текст"}):
        file.write_text(encode(dict(digest=digest, notes=data)), encoding="utf-8")
        with pytest.raises(Blocked):
            observations(pinned, records)
