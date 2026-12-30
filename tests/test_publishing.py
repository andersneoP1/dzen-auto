import base64
import json
import socket
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from bs4 import BeautifulSoup

from dzen.automation.adapters import bundle, editor_text
from dzen.config import Settings
from dzen.demo import SAMPLE_REVIEW, SampleWriter, seed
from dzen.editorial import content, encode
from dzen.pipeline import demo, produce
from dzen.preview import build
from dzen.publishing import assemble, export, utm
from dzen.quality import process
from dzen.queue import MOSCOW, Blocked, schedule, work
from dzen.samples import SAMPLES
from dzen.visuals import SAMPLE_DIR


def test_full_demo(db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("Сеть в демо")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    cfg = Settings(tmp_path, demo=True)
    output = demo(db, cfg)
    assert len(list(output.glob("*.json"))) == 3
    assert not (tmp_path / "preview").exists()
    first = assemble(db, cfg, 1)
    assert first.demo and first.requires_author_review
    assert first.schema_version == 1
    assert first.blocks[-2].text in editor_text(first)
    assert [b.role for b in first.blocks if b.kind == "image"] == ["cover", "detail"]
    assert first.blocks[-1].kind == "cta"
    assert first.blocks[-2].kind == "quote"
    assert all((tmp_path / image.path).is_file() for image in first.images)
    assert json.loads(export(db, cfg, 1).read_text(encoding="utf-8"))["title"] == first.title
    assert first.fingerprint == assemble(db, cfg, 1).fingerprint
    root = build(db, cfg)
    docs = list(root.glob("*.html"))
    assert len(docs) == 4
    for doc in docs:
        html = BeautifulSoup(doc.read_text(encoding="utf-8"), "html.parser")
        assert len(html.select("h1")) == 1
        assert html.html["lang"] == "ru"
        assert html.select_one('meta[name="robots"]')["content"].startswith("noindex")
        assert not html.select('[href="rss.xml"]')
        if doc.name != "index.html":
            assert html.select_one('.next a[href*="utm_source=dzen"]')
            assert len(html.select(".pair a")) == 2
        for node in html.select("[src],a[href],link[href]"):
            url = urlsplit(node.get("src") or node["href"])
            if not url.scheme and url.path:
                assert (root / url.path).is_file()
            if url.fragment and not url.path:
                assert html.find(id=url.fragment)
    assert not list(root.glob("*.xml"))
    assert demo(db, cfg) == output
    assert build(db, cfg) == root
    assert db.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 3
    (root / "index.html").write_text("edited")
    with pytest.raises(Blocked):
        build(db, cfg)
    assert (root / "index.html").read_text() == "edited"


def test_no_overwrite(db: Connection, tmp_path: Path) -> None:
    existing = tmp_path / "preview"
    existing.mkdir()
    (existing / "index.html").write_text("owner")
    with pytest.raises(Blocked, match="чужой"):
        build(db, Settings(tmp_path))
    assert (existing / "index.html").read_text() == "owner"


def test_empty_or_unillustrated(db: Connection, tmp_path: Path) -> None:
    seed(db)
    process(db, SampleWriter(), "demo", demo=True)
    for demo_mode in (True, False):
        with pytest.raises(Blocked):
            build(db, Settings(tmp_path, demo=demo_mode))
    assert not (tmp_path / "preview").exists()
    with pytest.raises(Blocked):
        export(db, Settings(tmp_path, demo=True), 1)


def test_url() -> None:
    link = urlsplit(utm("https://example.org/a?x=v&utm_source=old#b", "crm", "crm-1"))
    assert parse_qs(link.query) == {
        "x": ["v"],
        "utm_medium": ["article"],
        "utm_source": ["dzen"],
        "utm_content": ["crm-1"],
        "utm_campaign": ["crm"],
    }
    assert link.fragment == "b"


@pytest.mark.parametrize("pause_detail", [False, True])
def test_queue_to_package(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pause_detail: bool
) -> None:
    # Рабочие классы с подставным HTTP-транспортом и вымышленными ключами.
    cfg = Settings(
        tmp_path,
        contact_url="https://example.org/contact?type=crm",
        cf_rights=True,
        keys={"cloudflare": "test", "openrouter": "test", "gemini": "test", "account": "a" * 32},
        confirmed=frozenset({"cloudflare", "openrouter", "gemini"}),
    )
    calls = []

    def mock(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.host)
        if req.url.host == "127.0.0.1":
            out = {"message": {"content": "тезисы"}}
        elif req.url.host == "generativelanguage.googleapis.com":
            if calls.count(req.url.host) == 1:
                obj = {"plan": ["план"]}
            else:
                obj = json.loads(content("examples.json"))["CRM"]
                obj["evidence"] = [{"url": SAMPLES[0].url, "quote": SAMPLES[0].body}]
            out = {"candidates": [{"content": {"parts": [{"text": encode(obj)}]}}]}
        elif req.url.host == "openrouter.ai":
            text = encode(SAMPLE_REVIEW)
            out = {"choices": [{"message": {"content": text}}], "model": "vendor/reviewer:free"}
        elif req.url.host == "api.cloudflare.com":
            if pause_detail and calls.count(req.url.host) == 2:
                return httpx.Response(429, headers={"retry-after": "3600"})
            role = "cover" if calls.count(req.url.host) == 1 else "detail"
            media = (SAMPLE_DIR / f"crm-{role}.webp").read_bytes()
            out = {"success": True, "result": {"image": base64.b64encode(media).decode()}}
        else:
            raise AssertionError
        return httpx.Response(200, json=out)

    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(**(kw | {"transport": httpx.MockTransport(mock)}))
    )
    seed(db)
    now = datetime.now(MOSCOW).replace(hour=9, minute=5)
    schedule(db, 2, now)
    clock = [int(now.timestamp())]
    monkeypatch.setattr("dzen.providers.time.time", lambda: clock[0])

    def handle(kind: str, data: dict) -> None:
        produce(db, cfg, data["slot"])

    if pause_detail:
        assert work(db, handle) == "waiting"
        assert db.execute("SELECT role FROM assets").fetchall()[0][0] == "cover"
        assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 1
        assert not (tmp_path / "articles").exists()
        clock[0] += 3599
        assert work(db, handle) is None
        clock[0] += 1
    assert work(db, handle) == "done"
    assert len(calls) == 6 + int(pause_detail)
    article = assemble(db, cfg, 1)
    assert article.schema_version == 2
    evidence = article.blocks[-2]
    copy = editor_text(article)
    assert evidence.kind == "quote" and evidence.text not in copy
    assert copy.endswith(evidence.url + "\n") and copy.index("Источники") > copy.index(
        article.blocks[-1].url
    )
    path = bundle(article, tmp_path) / "preview.html"
    page = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    assert not page.select("article blockquote")
    assert evidence.text in page.select_one("details blockquote").get_text()
    assert page.select_one("details blockquote a")["href"] == evidence.url
    assert "utm_medium=article" in article.blocks[-1].url
    assert "https://example.org/contact?type=crm" in article.blocks[-1].url
    assert not (tmp_path / "preview").exists()
    assert (tmp_path / "articles" / "1.json").is_file()
    assert db.execute("SELECT count(*) FROM usage WHERE outcome='ok'").fetchone()[0] == 6
    produce(db, cfg, f"{now.date()}-1")
    assert len(calls) == 6 + int(pause_detail)


def test_resume_custom_demo_slot(db: Connection, tmp_path: Path) -> None:
    seed(db)
    process(db, SampleWriter(), "demo-3", demo=True)
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    root = build(db, cfg)
    assert len(list(root.glob("*.html"))) == 4


@pytest.mark.parametrize(
    "target",
    [
        "",
        "http://example.org",
        "https://127.0.0.1",
        "https://example.org/?token=test",
        "https://a@b.example/home",
    ],
)
def test_invalid_service_link(tmp_path: Path, target: str) -> None:
    from dzen.config import service_url

    with pytest.raises(Blocked):
        service_url(Settings(tmp_path, contact_url=target), "CRM")


def test_category_link_and_demo_listing(
    db: Connection, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    import argparse

    from dzen.__main__ import run
    from dzen.config import service_url

    live = Settings(
        tmp_path,
        contact_url="https://example.org",
        service_urls={"CRM": "https://example.org/lead"},
    )
    assert service_url(live, "CRM") == "https://example.org/lead"
    assert service_url(live, "Процессы") == live.contact_url

    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    args = argparse.Namespace(command="articles")
    run(args, cfg, db)
    assert all(
        json.loads(s)["next"] == "author_review" for s in capsys.readouterr().out.splitlines()
    )
    (tmp_path / "articles" / "1.json").write_text("{}")
    run(args, cfg, db)
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["next"] == "export"
