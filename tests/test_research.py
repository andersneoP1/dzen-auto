from sqlite3 import Connection

import httpx
import pytest
from defusedxml.common import DefusedXmlException

from dzen.queue import Blocked
from dzen.research import Source, clean, fetch, ingest, parse_feed, plan, public_url, take
from dzen.samples import SAMPLES


def test_plan(db: Connection) -> None:
    for source in SAMPLES:
        assert ingest(db, source) == "planned"
    assert ingest(db, SAMPLES[0]) == "duplicate"
    twin = Source(
        "https://example.org/form", "Как проверить путь заявок с сайта в CRM", SAMPLES[0].body
    )
    assert ingest(db, twin) == "clustered"
    assert plan(db)[0]["sources"] == 2
    assert take(db, "a")["category"] == "CRM"
    assert take(db, "a")["id"] == take(db, "a")["id"]
    take(db, "b")
    take(db, "c")
    with pytest.raises(Blocked):
        take(db, "d")


def test_rss() -> None:
    raw = """<rss version="2.0"><channel><item><title>CRM</title><link>https://example.org/path?utm_source=x</link>
     <description><![CDATA[<b>Текст</b><script>noise</script>]]></description></item></channel></rss>"""
    assert parse_feed(raw.encode()) == [Source("https://example.org/path", "CRM", "Текст")]
    assert clean("<nav>other</nav><main>text</main>") == "text"
    with pytest.raises(DefusedXmlException):
        parse_feed(b"<!DOCTYPE rss><rss/>")


@pytest.mark.parametrize(
    "url", ["http://example.org", "https://name:pass@example.org", "https://localhost"]
)
def test_urls(url: str) -> None:
    with pytest.raises(ValueError):
        public_url(url)


def test_reject_private() -> None:
    with httpx.Client() as client, pytest.raises(ValueError):
        fetch("https://127.0.0.1", client)
