import json
from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest

from dzen.benchmark import compare, plan
from dzen.config import Settings
from dzen.demo import SampleWriter
from dzen.queue import Blocked


def test_plan_has_no_measurements(db: Connection, tmp_path: Path) -> None:
    names = ("openrouter", "groq")
    preview = plan(names)
    assert preview["requests"] == 0 and preview["max_requests"] == 6 and preview["results"] == []
    with pytest.raises(Blocked):
        compare(db, Settings(tmp_path), names)
    assert db.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 0


def test_comparison_has_no_fallback_or_editorial_side_effects(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ("openrouter", "groq")
    cfg = Settings(tmp_path, keys=dict.fromkeys(names, "test"), confirmed=frozenset(names))
    calls = []

    def mock(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        prompt = json.loads(request.content)["messages"][0]["content"]
        if request.url.host == "api.groq.com":
            return httpx.Response(429)
        reply = SampleWriter().ask("write", prompt)
        return httpx.Response(
            200,
            json={
                "model": "test/model",
                "usage": {"total_tokens": 500},
                "choices": [{"message": {"content": reply.text}}],
            },
        )

    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(**(kw | {"transport": httpx.MockTransport(mock)}))
    )
    file = compare(db, cfg, names)
    lines = [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 6 and len(calls) == 4
    for a, b in zip(lines[::2], lines[1::2], strict=True):
        assert a["prompt_sha256"] == b["prompt_sha256"]
        assert a["model"] == "test/model" and a["tokens"] == 500
        assert a["diagnostics"]["review"] is None and not a["diagnostics"]["approved"]
        assert b["status"] == "unavailable" and "diagnostics" not in b
    assert db.execute("SELECT count(*) FROM articles").fetchone()[0] == 0


def test_persistent_real_cases_resume(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dzen.benchmark import ranking, trials

    names = ("openrouter", "groq")
    cfg = Settings(
        tmp_path, confirmed=frozenset(names), keys=dict.fromkeys(names, "test"), scope="test"
    )
    calls = []
    now = [100000]
    monkeypatch.setattr("dzen.providers.time.time", lambda: now[0])

    def mock(request: httpx.Request) -> httpx.Response:
        assert not db.in_transaction
        calls.append(request.url.host)
        if len(calls) == 2:
            return httpx.Response(429, headers={"retry-after": "180"})
        question = json.loads(request.content)["messages"][0]["content"]
        if "полем keep" in question:
            answer = {"keep": [False, True, True, request.url.host == "openrouter.ai"]}
        else:
            data = json.loads(question.split("ДАННЫЕ\n")[-1])
            ref = data["sources"][0]
            answer = {
                "title": data["topic"],
                "description": "Текст",
                "cta": "Обсудите схему.",
                "sections": [{"heading": "Сверка", "steps": ["Проверьте очередь."]}],
                "evidence": [{"url": ref["url"], "quote": ref["body"]}],
            }
        return httpx.Response(
            200,
            json={
                "model": "test/model",
                "choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}],
            },
        )

    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(**(kw | {"transport": httpx.MockTransport(mock)}))
    )
    assert trials(db, cfg, names) == [] and not calls
    first = trials(db, cfg, names, run=True)
    assert len(calls) == 5 and ranking(first)[1] == ()
    assert trials(db, cfg, names, run=True) == first and len(calls) == 5
    now[0] += 180
    second = trials(db, cfg, names, run=True)
    assert len(second) == 8 and len(calls) == 9
    assert trials(db, cfg, names, run=True) == second and len(calls) == 9
    assert db.execute("SELECT count(*) FROM usage WHERE scope='test'").fetchone()[0] == 9
    for a, b in zip(second[::2], second[1::2], strict=True):
        assert a["prompt_sha256"] == b["prompt_sha256"]
    summary, order = ranking(second)
    assert len(order) == 2 and len(set(order)) == 2
    assert [s["editor_hits"] for s in summary] == [3, 4]
    assert all(r["tokens"] is None and r["tokens_n"] == 0 for r in summary)
    assert db.execute("SELECT count(*) FROM articles").fetchone()[0] == 0
