from pathlib import Path
from sqlite3 import Connection

import httpx
import pytest
from dotenv import dotenv_values

from dzen.config import Settings
from dzen.providers import CATALOG, BudgetGuard
from dzen.queue import Blocked
from dzen.setup_keys import KEYS, STEPS, candidate, ensure_env, save_env


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*KEYS, "DA_FREE_ONLY_CONFIRMED", "DA_CF_RIGHTS_CONFIRMED"):
        monkeypatch.delenv(name, raising=False)


def test_save_only_confirmed_and_preserve(tmp_path: Path) -> None:
    template = tmp_path / ".env.example"
    template.write_bytes(b"# own\r\nDA_DAILY=3\r\nGEMINI_API_KEY=\r\nOTHER='a b' # note\r\n")
    path = ensure_env(tmp_path)
    assert template.read_bytes() == path.read_bytes()
    settings = Settings(tmp_path, confirmed=frozenset({"groq"}))
    fields = {"GEMINI_API_KEY": "test_only"}
    with pytest.raises(Blocked):
        candidate(settings, STEPS[0], fields, False, False)
    cfg, updates = candidate(settings, STEPS[0], fields, True, False)
    assert "test_only" not in repr(cfg)
    save_env(path, updates)
    assert ensure_env(tmp_path) == path
    assert b"# own\r\nDA_DAILY=3\r\n" in path.read_bytes()
    assert b"OTHER='a b' # note\r\n" in path.read_bytes()
    assert dict(dotenv_values(path)) == {
        "OTHER": "a b",
        "DA_DAILY": "3",
        "GEMINI_API_KEY": "test_only",
        "DA_FREE_ONLY_CONFIRMED": "gemini,groq",
    }
    assert not list(tmp_path.glob(".env.*/old"))
    original = path.read_bytes()
    with pytest.raises(ValueError):
        save_env(path, {"GEMINI_API_KEY": "new\nDA_CF_RIGHTS_CONFIRMED=1"})
    assert path.read_bytes() == original


def test_cloudflare_rights_separate(tmp_path: Path) -> None:
    fields = {"CF_API_TOKEN": "test_only", "CF_ACCOUNT_ID": "b" * 32}
    settings = Settings(tmp_path)
    for free, rights in ((False, False), (True, False), (False, True)):
        with pytest.raises(Blocked):
            candidate(settings, STEPS[-1], fields, free, rights)
    cfg, changes = candidate(settings, STEPS[-1], fields, True, True)
    assert changes["DA_CF_RIGHTS_CONFIRMED"] == "1"
    assert cfg.cf_rights and "cloudflare" in cfg.confirmed


def test_only_guarded_catalogues(db: Connection, tmp_path: Path) -> None:
    cfg = Settings(
        tmp_path,
        keys={"cloudflare": "test_only", "account": "a" * 32},
        cf_rights=True,
        confirmed=frozenset({"cloudflare"}),
    )

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and not db.in_transaction
        assert db.execute("SELECT COUNT(*) FROM usage WHERE outcome='reserved'").fetchone()[0] == 1
        if request.url.host == "127.0.0.1":
            assert "authorization" not in request.headers
            return httpx.Response(200, json={"models": [{"name": "qwen:latest"}]})
        assert request.url.host == "api.cloudflare.com"
        return httpx.Response(
            200, json={"success": True, "result": [{"name": CATALOG["cloudflare"].model}]}
        )

    transport = httpx.MockTransport(reply)
    with pytest.raises(Blocked):
        BudgetGuard(db, Settings(tmp_path)).discover("cloudflare", transport)
    guard = BudgetGuard(db, cfg)
    assert guard.discover("ollama", transport) == ["qwen:latest"]
    assert guard.discover("cloudflare", transport) == [CATALOG["cloudflare"].model]
    assert [r[0] for r in db.execute("SELECT outcome FROM usage ORDER BY id")] == [
        "missing_model",
        "ok",
    ]
