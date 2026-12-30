"""Мастер тестируется только во временной установке с вымышленными данными."""

import os
import socket
from contextlib import closing
from pathlib import Path

import pytest

from dzen.automation.settings import control, setting
from dzen.config import ROOT, load
from dzen.control.setup import credentials
from dzen.db import connect
from dzen.onboarding import Account, persist, plan, public_fields, resume, validate_options
from dzen.providers import BudgetGuard
from dzen.queue import Blocked
from dzen.runtime.instance import Instance
from dzen.runtime.snapshots import check, readonly
from dzen.setup_keys import KEYS

TOKEN = "123456789:" + "f" * 35


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def offline(*args: object, **kwargs: object) -> None:
        pytest.fail("Мастер вызвал сеть")

    monkeypatch.setattr(socket, "getaddrinfo", offline)
    monkeypatch.setattr(socket.socket, "connect", offline)
    for k in list(os.environ):
        if k.startswith("DA_") or k in KEYS:
            monkeypatch.delenv(k)
    root = (tmp_path / "Редакция без сети").resolve()
    root.mkdir()
    (root / ".env.example").write_bytes((ROOT / ".env.example").read_bytes())
    return root


def options(home: Path) -> dict[str, str]:
    return public_fields(load(root=home)) | {
        "DA_CONTACT_URL": "https://example.org/help?topic=crm&mode=open",
        "DA_FEEDS": "https://example.org/rss, https://docs.example.org/atom",
        "DA_PRIMARY_DOMAINS": "docs.example.org",
        "DA_PUBLICATION_DAILY": "1",
        "DA_DAILY": "3",
    }


def accounts() -> dict[str, Account]:
    return {
        "gemini": Account({"GEMINI_API_KEY": "fixture-gemini"}, True),
        "openrouter": Account({"OPENROUTER_API_KEY": "fixture-router"}, True),
        "cloudflare": Account(
            {"CF_API_TOKEN": "fixture-workers", "CF_ACCOUNT_ID": "b" * 32}, True, True
        ),
    }


def test_save_paused_and_skip_old_accounts(home: Path) -> None:
    env = home / ".env"
    env.write_bytes(
        b"# own\r\nUNRELATED='keep me'\r\nDA_FREE_ONLY_CONFIRMED=groq\r\nGROQ_API_KEY=fixture-old\r\n"
    )
    bot = home / "local/telegram.json"
    cfg = load(root=home)
    draft = plan(home, options(home), accounts(), telegram=True, owner="123456", token=TOKEN)
    assert not bot.exists() and not cfg.home.exists()
    assert not draft.warnings
    assert "fixture-" not in repr(draft) and TOKEN not in repr(draft)
    assert persist(home, draft) == "paused"
    cfg = load(root=home)
    assert cfg == draft.cfg and cfg.daily == 3 and cfg.publication_daily == 1
    assert cfg.confirmed == {"gemini", "cloudflare", "openrouter"}
    assert cfg.keys["groq"] == "fixture-old" and cfg.cf_rights
    assert cfg.telegram_enabled and credentials(bot) == draft.telegram
    assert cfg.feeds == ("https://example.org/rss", "https://docs.example.org/atom")
    assert b"# own\r\nUNRELATED='keep me'" in env.read_bytes()
    with closing(connect(cfg.home)) as db:
        assert not BudgetGuard(db, cfg).enabled("groq")
        assert not db.execute("SELECT * FROM usage").fetchone()
        assert not (cfg.home / "review-007.2").exists()
        assert control(db)["mode"] == "paused"
        with Instance(cfg.home):
            resume(cfg)
        assert control(db)["mode"] == "running"
    second = plan(home, options(home), {})
    assert not second.cfg.telegram_enabled
    assert persist(home, second) == "paused"
    assert credentials(bot) == draft.telegram
    assert not load(root=home).confirmed and not load(root=home).cf_rights
    (snapshot,) = (cfg.home / "snapshots").iterdir()
    with closing(readonly(snapshot / "editor.sqlite3")) as before:
        check(before)
        assert control(before)["mode"] == "running"
    with closing(connect(cfg.home)) as db:
        assert not BudgetGuard(db, load(root=home)).enabled("gemini")
        setting(db, cfg, control(db)["revision"], "mode", "emergency")
    assert persist(home, second) == "emergency"
    assert not [p for p in home.glob(".env.*") if p.is_dir()]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("DA_CONTACT_URL", "https://127.0.0.1/service"),
        ("DA_FEEDS", "http://example.org/rss"),
        ("DA_FEEDS", "https://example.org/data?to=secret%40example.org"),
        ("DA_MIN_INTERVAL_MINUTES", "1441"),
        ("DA_DAILY", "0"),
        ("DA_PUBLICATION_DAILY", "20"),
        ("DA_AUTHOR_ROUTES", "gemini,ollama"),
        ("DA_REVIEW_ROUTES", "fake"),
        ("DA_PRIMARY_DOMAINS", "https://example.org"),
        ("DA_CONTACT_URL", "https://example.org/\nDA_DAILY=3"),
    ],
)
def test_bad_public_fields_are_not_saved(home: Path, key: str, value: str) -> None:
    with pytest.raises(Blocked):
        validate_options(home, options(home) | {key: value})
    assert not (home / ".env").exists()


def test_explicit_free_and_rights_and_owner(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = options(home)
    for account in (
        Account({"CF_API_TOKEN": "fixture-workers"}),
        Account({}, True, False),
        Account({}, False, True),
    ):
        with pytest.raises(Blocked):
            plan(home, data, {"cloudflare": account})
    for consent, owner, token in [
        (False, "123", TOKEN),
        (True, "", TOKEN),
        (True, "-10000", TOKEN),
        (True, "123", "bad"),
        (True, "", ""),
    ]:
        with pytest.raises(Blocked):
            plan(home, data, {}, telegram=consent, owner=owner, token=token)
    draft = plan(home, data, {})
    with Instance(draft.cfg.home), pytest.raises(Blocked):
        persist(home, draft)
    monkeypatch.setenv("DA_FREE_ONLY_CONFIRMED", "groq")
    with pytest.raises(Blocked, match="перекрывают"):
        plan(home, data, {})
    assert not (home / ".env").exists() and not (home / "local/telegram.json").exists()


def test_failed_settings_replace_keeps_previous_files(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = plan(home, options(home), accounts(), telegram=True, owner="12345", token=TOKEN)
    persist(home, draft)
    start = (home / ".env").read_bytes()
    other = plan(home, options(home), {}, telegram=True, owner="23456", token=TOKEN)
    replace = os.replace

    def failure(src: Path, dst: Path) -> None:
        if dst == home / ".env":
            raise PermissionError
        replace(src, dst)

    monkeypatch.setattr(os, "replace", failure)
    with pytest.raises(PermissionError):
        persist(home, other)
    assert (home / ".env").read_bytes() == start
    assert credentials(home / "local/telegram.json") == draft.telegram


def test_reuse_only_after_explicit_confirmation(home: Path) -> None:
    original = plan(home, options(home), accounts(), telegram=True, owner="12345", token=TOKEN)
    persist(home, original)
    next_plan = plan(home, options(home), {"gemini": Account({}, True)}, telegram=True)
    assert next_plan.cfg.confirmed == {"gemini"} and not next_plan.cfg.cf_rights
    assert next_plan.telegram == original.telegram
    assert next_plan.warnings
    with pytest.raises(Blocked):
        resume(next_plan.cfg)
