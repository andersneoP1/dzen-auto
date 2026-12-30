import base64
import json
import socket
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import httpx
import pytest
from bs4 import BeautifulSoup

from dzen.config import Settings
from dzen.demo import SampleWriter, seed
from dzen.editorial import content, encode
from dzen.pipeline import demo, produce
from dzen.quality import process
from dzen.queue import Blocked, schedule, work
from dzen.samples import SAMPLES
from dzen.site import build, pages, utm
from dzen.visuals import SAMPLE_DIR


def test_full_demo(db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("Сеть в демо")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    cfg = Settings(tmp_path, demo=True)
    root = demo(db, cfg)
    docs = list(root.glob("*.html"))
    assert len(docs) == 4
    for doc in docs:
        html = BeautifulSoup(doc.read_text(encoding="utf-8"), "html.parser")
        assert len(html.select("h1")) == 1
        assert html.html["lang"] == "ru"
        assert html.select_one('meta[name="robots"]')["content"].startswith("noindex")
        data = json.loads(html.select_one('script[type="application/ld+json"]').string)
        assert data["url"] == html.select_one("link[rel=canonical]")["href"]
        assert data["image"] == html.select_one('meta[property="og:image"]')["content"]
        if doc.name != "index.html":
            assert data["@type"] == "BlogPosting" and data["citation"]
            assert len(html.select(".pair a")) == 2
        for node in html.select("[src],a[href],link[href]"):
            url = urlsplit(node.get("src") or node["href"])
            if not url.scheme and url.path:
                assert (root / url.path).is_file()
            if url.fragment and not url.path:
                assert html.find(id=url.fragment)
    assert len(ET.parse(root / "sitemap.xml").getroot()) == 4
    entries = ET.parse(root / "rss.xml").findall("channel/item")
    assert len(entries) == 3
    assert all(
        "utm_medium=rss" in i.findtext("link") and "utm" not in i.findtext("guid") for i in entries
    )
    assert "Disallow: /" in (root / "robots.txt").read_text()
    assert demo(db, cfg) == root
    with ZipFile(pages(db, cfg)) as package:
        assert package.testzip() is None
        assert {"index.html", "rss.xml", "robots.txt", "sitemap.xml"} <= set(package.namelist())
        assert not any(name.endswith((".sqlite3", ".env", ".log")) for name in package.namelist())
    assert db.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 3
    (root / "index.html").write_text("edited")
    with pytest.raises(Blocked):
        build(db, cfg)
    assert (root / "index.html").read_text() == "edited"


def test_no_overwrite(db: Connection, tmp_path: Path) -> None:
    existing = tmp_path / "site"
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
    assert not (tmp_path / "site").exists()


def test_url() -> None:
    link = urlsplit(utm("https://example.org/a?x=v&utm_source=old#b", "article", "crm-1"))
    assert parse_qs(link.query) == {
        "x": ["v"],
        "utm_medium": ["article"],
        "utm_source": ["dzen_auto"],
        "utm_campaign": ["crm-1"],
    }
    assert link.fragment == "b"


def test_queue_to_site(db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Рабочие классы с подставным HTTP-транспортом и вымышленными ключами.
    cfg = Settings(
        tmp_path,
        base_url="https://example.org/blog",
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
        elif req.url.host == "openrouter.ai":
            if calls.count(req.url.host) == 1:
                obj = {"plan": ["план"]}
            else:
                obj = json.loads(content("examples.json"))["CRM"]
                obj["evidence"] = [{"url": SAMPLES[0].url, "quote": SAMPLES[0].body}]
            out = {"choices": [{"message": {"content": encode(obj)}}]}
        elif req.url.host == "generativelanguage.googleapis.com":
            text = encode({"approved": True, "unsupported": [], "issues": []})
            out = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        elif req.url.host == "api.cloudflare.com":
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
    now = datetime.now().replace(hour=20)
    schedule(db, 2, now)
    assert work(db, lambda k, v: produce(db, cfg, v["slot"]), int(now.timestamp())) == "done"
    assert len(calls) == 6
    article = (tmp_path / "site" / "crm-1.html").read_text(encoding="utf-8")
    assert "utm_medium=article" in article and "noindex" not in article
    assert "https://example.org/blog/crm-1.html" in article
    assert db.execute("SELECT count(*) FROM usage WHERE outcome='ok'").fetchone()[0] == 6
    produce(db, cfg, f"{now.date()}-1")
    assert len(calls) == 6


def test_resume_custom_demo_slot(db: Connection, tmp_path: Path) -> None:
    seed(db)
    process(db, SampleWriter(), "demo-3", demo=True)
    root = demo(db, Settings(tmp_path, demo=True))
    assert len(list(root.glob("*.html"))) == 4
