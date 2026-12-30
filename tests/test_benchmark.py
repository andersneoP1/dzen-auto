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
