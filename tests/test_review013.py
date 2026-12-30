"""Проверка изоляции и сборки на искусственных данных без передачи в сеть."""

import json
from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection
from zipfile import ZipFile

import httpx
import pytest
from bs4 import BeautifulSoup

from dzen.assignments import CONTROL, FOLDER, SERIES, pin
from dzen.config import Settings
from dzen.editorial import encode
from dzen.quality import evaluate
from dzen.queue import Blocked
from dzen.review013 import MEMBER, build
from dzen.trial013 import run, settings


def test_scope_and_selection(tmp_path: Path, db: Connection) -> None:
    owner = Settings(
        tmp_path / "live", confirmed=frozenset({"gemini", "groq"}), keys={"gemini": "fixture"}
    )
    selection = owner.home / FOLDER / "setup.json"
    selection.parent.mkdir(parents=True)
    selection.write_text(encode({"selected": ["groq", "cloudflare"]}), encoding="utf-8")
    isolated = settings(owner, tmp_path / "control")
    assert isolated.confirmed == {"groq"} and not isolated.telegram_enabled and not isolated.feeds
    assert isolated.quota_history == owner.home / "editor.sqlite3"
    assert not owner.home.joinpath("editor.sqlite3").exists()
    for path in (tmp_path, owner.home, owner.home / "nested"):
        with pytest.raises(Blocked):
            settings(owner, path)
    with pytest.raises(Blocked):
        run(db, owner)
    with httpx.Client() as client:
        with pytest.raises(Blocked):
            pin(db, owner, CONTROL[0], client)
        with pytest.raises(Blocked):
            pin(db, isolated, SERIES[0], client)
    assert db.execute("SELECT COUNT(*) FROM topics").fetchone()[0] == 0


def test_partial_is_readable_without_credentials(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = Settings(
        tmp_path, scope="013", telegram_enabled=False, quota_history=tmp_path / "other.sqlite3"
    )
    refs = {ref["url"]: ref["body"] for item in CONTROL for ref in item.sources}

    def fetch(url: str, client: httpx.Client) -> bytes:
        assert not db.in_transaction
        return ("<html><meta charset=utf-8><p>" + refs[url] + "</p></html>").encode()

    monkeypatch.setattr("dzen.assignments.fetch", fetch)
    reasons = run(db, cfg)
    assert len(reasons) == 3
    assert not db.execute("SELECT * FROM usage").fetchone()
    key = "private_test_value"
    source = CONTROL[0].sources[0]
    draft = dict(
        title="Только тест <script>bad()</script>",
        description="Учебный анонс",
        sections=[dict(heading="Короткий раздел", steps=["Учебная фраза."])],
        cta="Тест",
        evidence=[dict(url=source["url"], quote=source["body"])],
    )
    with db:
        db.execute(
            """UPDATE articles SET draft=?,state='draft',author='groq',model='fixture'
                      WHERE id=1""",
            (encode(draft),),
        )
    folder = tmp_path / "review-013"
    folder.mkdir()
    (folder / ".env").write_text(key)
    (folder / "leftover.txt").write_text(key)
    previous = tmp_path / "old"
    (previous / "articles").mkdir(parents=True)
    (previous / "articles" / "01.json").write_text(
        encode(
            dict(
                approved=True,
                topic=SERIES[0].title,
                refs=SERIES[0].sources,
                draft=draft,
                contributor="Codex",
                images={},
                private=key,
            )
        ),
        encoding="utf-8",
    )
    path = build(db, cfg, previous, reasons)
    page = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    assert not page.select("script")
    assert len(page.select("article")) == 3
    assert page.select_one("#old-1") and page.select_one("#article-1 .reading")
    assert not db.in_transaction
    archive = folder / "review-013.zip"
    with ZipFile(archive) as z:
        assert z.testzip() is None and all(MEMBER.fullmatch(n) for n in z.namelist())
        assert not any(key.encode() in z.read(n) for n in z.namelist())
        report = json.loads(z.read("report.json"))
        assert report["status"] == "PARTIAL" and report["counts"] == dict(
            texts=1, accepted=0, images=0, ready=0, sources=6
        )
        assert not report["calls"] and not report["usage"]
        assert sum(report["calls_by_role"].values()) == 0
        assert report["articles"][0]["version"] == 1
        assert all(q["remaining"] is None for q in report["quotas"])
        assert len(page.select(".quotas tbody tr")) == len(report["quotas"])
        assert (
            report["comparison"]["pairs"][0]["before"] == report["comparison"]["pairs"][0]["after"]
        )
        assert report["articles"][0]["local"]["approved"] is False
        assert any("обоих" in e for e in report["articles"][0]["local"]["errors"])
        assert "без допуска" in z.read("articles/01.txt").decode()
        assert "before/01.json" in z.namelist()
    saved = archive.read_bytes()
    with pytest.raises(Blocked):
        build(db, replace(cfg, keys={"groq": "Учебная фраза"}), previous, reasons)
    with pytest.raises(Blocked):
        build(db, cfg, previous, {CONTROL[0].slot: "mail@example.org"})
    with db:
        db.execute("""INSERT INTO usage(provider,model,task,started,scope,mock)
          VALUES('groq','fixture','review',1,'013',1)""")
    with pytest.raises(Blocked):
        build(db, cfg, previous, reasons)
    assert saved == archive.read_bytes()


def test_review_does_not_confuse_resubmission_with_previous_check(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = Settings(tmp_path, scope="013", telegram_enabled=False)
    item = CONTROL[0]
    pages = {r["url"]: r["body"] for r in item.sources}
    monkeypatch.setattr(
        "dzen.assignments.fetch",
        lambda url, client: ("<html><meta charset=utf-8><p>" + pages[url] + "</p></html>").encode(),
    )
    with httpx.Client() as client:
        pin(db, cfg, item, client)
    draft = dict(
        title="Учебный пример повторной отправки",
        description="Тест",
        sections=[dict(heading="Тест", steps=["Учебная фраза."])],
        cta="Тест",
        evidence=[dict(url=url, quote=body) for url, body in pages.items()],
    )
    local = evaluate(draft, item.sources, None, [], preflight=True)
    local.update(author="groq", model="model", reviewer=None, reviewer_model=None, local_only=True)
    with db:
        db.execute(
            """UPDATE articles SET draft=?,state='draft',author='groq',model='model',
            revisions=1 WHERE id=1""",
            (encode(draft),),
        )
        db.execute(
            """INSERT INTO checks(article_id,revision,report,reviewed_draft)
            VALUES(1,0,?,?)""",
            (encode(local), encode(draft)),
        )
    output = build(db, cfg, tmp_path / "old", {item.slot: "Текст · ожидание квоты"})
    with ZipFile(output.with_name("review-013.zip")) as archive:
        record = json.loads(archive.read("articles/01.json"))
        assert record["version"] == 2 and record["local"] and not record["approved"]
        assert record["reason"] == "Независимая рецензия · ожидание квоты"
        assert not record["checks"][0]["current"]
        assert record["checks"][0]["file"] == "versions/01-1.txt" in archive.namelist()
    with db:
        db.execute(
            """INSERT INTO editorial_edits(article_id,revision,previous_draft,edited_hash,contributor)
            VALUES(1,1,?,'fixture','Автор')""",
            (encode(draft),),
        )
    with pytest.raises(Blocked, match="исходный материал"):
        build(db, cfg, tmp_path / "old", {})
