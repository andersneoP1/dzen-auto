from pathlib import Path
from sqlite3 import Connection

import pytest

from dzen.config import ROOT, Settings
from dzen.demo import SampleWriter
from dzen.editorial import prepare, sources
from dzen.research import Source, ingest, plan, scan
from dzen.samples import SAMPLES
from dzen.semantics import same_topic, similarity


def test_synonyms_and_different_intent(db: Connection) -> None:
    title = "Почему пропадают заявки с сайта в CRM"
    equivalent = "Куда теряются обращения с вебсайта в СРМ"
    different = "Как распределить заявки с сайта в CRM"
    for i, (name, result) in enumerate(
        ((title, "planned"), (equivalent, "clustered"), (different, "planned"))
    ):
        assert ingest(db, Source(f"https://example.org/{i}", name, SAMPLES[0].body)) == result
    assert same_topic(title, equivalent)
    assert not same_topic(title, different)
    assert len(plan(db)) == 2


def test_primary_evidence_is_frozen(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(tmp_path, primary_domains=("docs.example.org",))
    ingest(db, SAMPLES[0], cfg)
    first = "https://docs.example.org/a"
    for link in (first, "https://docs.example.org/b", "https://example.net/c"):
        ingest(db, Source(link, SAMPLES[0].title, SAMPLES[0].body), cfg)
    item = plan(db)[0]
    assert item["rank"] > item["score"] and "проверка" in item["intent"]
    prepare(db, SampleWriter(), "demo", demo=True)
    before = sources(db, item["id"])
    assert before[0]["url"] == first and len(before) == 3
    ingest(db, Source("https://docs.example.org/d", SAMPLES[0].title, SAMPLES[0].body * 30), cfg)
    assert sources(db, item["id"]) == before


def test_only_enrich_feed_domain(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def fetch(url: str, client: object) -> bytes:
        calls.append(url)
        if url.endswith("/rss"):
            return """<rss version="2.0"><channel>
            <item><title>Проверка CRM</title><link>https://example.org/doc</link></item>
            <item><title>Проверка CRM</title><link>https://other.example/doc</link></item>
            </channel></rss>""".encode()
        return ("<html><meta charset='utf-8'><main>" + SAMPLES[0].body + "</main></html>").encode()

    monkeypatch.setattr("dzen.research.fetch", fetch)
    cfg = Settings(tmp_path, feeds=("https://example.org/rss",), enrich=True)
    result = scan(db, cfg.feeds, cfg)
    assert result["enriched"] == 1 and result["planned"] == 1
    assert calls == [cfg.feeds[0], "https://example.org/doc"]


def test_contact_data_is_filtered(db: Connection) -> None:
    assert (
        ingest(db, Source(SAMPLES[0].url, SAMPLES[0].title, SAMPLES[0].body + " mail@example.org"))
        == "skipped"
    )


@pytest.mark.skipif(
    not (ROOT / "local/minilm/tokenizer.json").exists(), reason="Нет локальных весов MiniLM"
)
def test_real_local_embeddings() -> None:
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    a, b = "Интеграция интернет-магазина с CRM", "Подключение онлайн-магазина к CRM"
    assert similarity(a, b) < 0.87 and same_topic(a, b, semantic=True)
    assert not same_topic(a, "Отмена визита к мастеру", semantic=True)
