from dataclasses import replace
from pathlib import Path
from sqlite3 import Connection

import pytest
from bs4 import BeautifulSoup

from dzen.automation.adapters import bundle, original_preview, reader
from dzen.config import Settings
from dzen.pipeline import demo
from dzen.publishing import assemble
from dzen.queue import Blocked


def test_new_manual_bundle_and_preservation_of_previous_preview(db: Connection, tmp_path: Path):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    article = assemble(db, cfg, 2)
    folder = bundle(article, tmp_path, approved=True)
    file = folder / "preview.html"
    assert file.read_bytes() == reader(article, mock=False)
    page = BeautifulSoup(file.read_bytes(), "html.parser")
    assert len(page.select("[data-copy]")) == 5
    assert len(page.select("article li")) == sum(b.kind == "list_item" for b in article.blocks)
    assert page.select_one("article .cta a")["href"] == article.blocks[-1].url
    assert [i["alt"] for i in page.select("img")] == [i.alt for i in article.images]
    assert [i.get_text() for i in page.select("figcaption")] == [i.alt for i in article.images]
    assert "example.org" in page.select_one(".notice").get_text()
    assert len(list(folder.iterdir())) == 5
    assert bundle(article, tmp_path, approved=True) == folder

    legacy = original_preview(article, True)
    file.write_bytes(legacy)
    assert bundle(article, tmp_path, approved=True) == folder
    assert file.read_bytes() == legacy
    file.write_bytes(legacy + b"owner")
    with pytest.raises(Blocked, match="изменён"):
        bundle(article, tmp_path, approved=True)
    assert file.read_bytes() == legacy + b"owner"


def test_references_and_markup_do_not_enter_the_script(db: Connection, tmp_path: Path):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    text = '</h1><script>alert("тест")</script>'
    article = replace(assemble(db, cfg, 1), title=text, schema_version=2)
    page = BeautifulSoup(reader(article, mock=True), "html.parser")
    assert page.select_one("h1").get_text() == text
    assert not page.select("article blockquote") and page.select("details blockquote a")
    assert len(page.select("script")) == 1
    assert "alert(" not in page.select_one("script").get_text()
    policy = page.select_one('meta[http-equiv="Content-Security-Policy"]')["content"]
    assert "default-src 'none'" in policy and "script-src 'sha256-" in policy


def test_handoff_does_not_follow_redirected_output(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    article = assemble(db, cfg, 1)
    resolve = Path.resolve

    def redirect(path, *args, **kwargs):
        if "handoff" in path.parts:
            return tmp_path / "other" / path.name
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirect)
    with pytest.raises(Blocked, match="рабочей папке"):
        bundle(article, tmp_path, approved=True)
    assert not (tmp_path / "handoff").exists()
    assert not (tmp_path / "other").exists()
