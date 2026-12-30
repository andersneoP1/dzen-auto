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
    result = json.loads((index.parent / "report.json").read_text(encoding="utf-8"))
    assert result["status"] == "PARTIAL" and result["retry"]
    assert "Не завершено сравнение для groq." in result["reasons"]


def test_offline_report_respects_global_budget_stop(db: Connection, pinned: Settings) -> None:
    with db:
        db.execute(
            """INSERT INTO usage(provider,model,task,started,outcome)
               VALUES('openrouter','test','write',1,'budget_violation')"""
        )
    index = build(db, pinned, reasons=[])
    result = json.loads((index.parent / "report.json").read_text(encoding="utf-8"))
    assert result["status"] == "PARTIAL"
    assert any("Budget Guard" in r for r in result["reasons"])


def test_calculator_script_is_pinned_and_content_is_escaped(
    db: Connection, pinned: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64
    import hashlib

    from bs4 import BeautifulSoup

    from dzen.review import snapshot

    data = snapshot(db, pinned, {}, reasons=[])
    assert not BeautifulSoup(build(db, pinned, reasons=[]).read_bytes(), "html.parser").select(
        "script"
    )
    # Только данные шаблона в тестовой папке. Оценки, рецензии и вызовы моделей не создаются.
    data["articles"][1].update(
        approved=True,
        author="test",
        model="<script>invalid()</script>",
        reviewer="other",
        reviewer_model="test-review",
        contributor=None,
        editions=1,
        reviews=1,
        draft=dict(title="Пример", description="Текст", sections=[], cta="Тест"),
    )
    monkeypatch.setattr("dzen.review.snapshot", lambda *args, **kwargs: data)
    html = build(db, pinned, reasons=[]).read_text(encoding="utf-8")
    page = BeautifulSoup(html, "html.parser")
    assert len(page.select("#minutes input[required]")) == 3
    (script,) = page.select("script")
    expected = base64.b64encode(hashlib.sha256(script.string.encode()).digest()).decode()
    csp = page.select_one("meta[http-equiv]")["content"]
    assert f"script-src 'sha256-{expected}'" in csp
    assert "default-src 'none'" in csp and "form-action 'none'" in csp
    assert "invalid()" not in script.string and not script.has_attr("src")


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


def test_new_assignment_keeps_history_and_slot(db: Connection, pinned: Settings) -> None:
    from dzen.editorial import article, encode, prepare
    from dzen.providers import Reply
    from dzen.quality import edition_revision, process, recommission

    item = SERIES[1]
    brief = "Составьте новый план с другим учебным примером и сравнением двух условий на смене."

    class Writer:
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            if task == "outline":
                assert (brief in prompt) == (article(db, 2)["revisions"] > 2)
                return Reply(encode({"plan": ["Замер времени"]}), "groq", "test")
            if task == "review":
                return Reply(
                    encode(dict(approved=False, issues=["Слишком коротко"], unsupported=[])),
                    "gemini",
                    "other",
                )
            draft = dict(
                title="Как замерить время на запись в салоне",
                description="Учебный пример",
                sections=[dict(heading="Замер", steps=["Проверьте журнал."])],
                evidence=[dict(url=r["url"], quote=r["body"]) for r in item.sources],
                cta="Опишите процесс.",
            )
            return Reply(encode(draft), "groq", "test")

    with pytest.raises(Blocked):
        recommission(db, 2, "", brief)
    with pytest.raises(Blocked, match="двух доработок"):
        process(db, Writer(), item.slot)
    old = article(db, 2)
    for expected, assignment in [
        (old["draft"] + " ", brief),
        (old["draft"], brief + " test@example.org"),
    ]:
        with pytest.raises(Blocked):
            recommission(db, 2, expected, assignment)
    recommission(db, 2, old["draft"], brief)
    row = article(db, 2)
    assert row["state"] == "noted" and not row["draft"] and not row["reviewer"]
    assert row["topic_id"] == old["topic_id"] and row["source_ids"] == old["source_ids"]
    assert edition_revision(db, row) == 0 and row["revisions"] == 3
    from dzen.automation.editions import remaining_rewrites

    assert remaining_rewrites(db, 2) == 2
    assert json.loads(db.execute("SELECT snapshot FROM rejected_editions").fetchone()[0]) == dict(
        old
    )
    assert prepare(db, Writer(), item.slot, draft_only=True) == 2
    with pytest.raises(Blocked, match="двух доработок"):
        process(db, Writer(), item.slot)
    assert db.execute("SELECT count(*) FROM checks WHERE article_id=2").fetchone()[0] == 6
    with pytest.raises(Blocked):
        recommission(db, 2, article(db, 2)["draft"], brief)
