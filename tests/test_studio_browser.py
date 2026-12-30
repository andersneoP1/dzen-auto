"""Настоящий Chromium, без подключения к Студии и без доступа к буферу владельца."""

import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib.util import find_spec
from pathlib import Path
from sqlite3 import Connection

import pytest
from PIL import Image

from dzen.automation import editions as ed
from dzen.automation import releases as rel
from dzen.automation import studio
from dzen.automation.__main__ import arguments, execute
from dzen.automation.adapters import reader
from dzen.automation.settings import setting
from dzen.automation.worker import step
from dzen.config import Settings
from dzen.pipeline import demo
from dzen.publishing import Publisher, assemble
from dzen.queue import Blocked, enqueue
from dzen.studio import DzenPublisher, Mode, rehearsal
from dzen.studio.check import check_original
from dzen.studio.document import document
from dzen.studio.publisher import draft_folder
from tests.test_control import NOW, Chat
from tests.test_control_paths import press
from tests.test_releases import NOTE

pytestmark = pytest.mark.skipif(
    find_spec("playwright") is None and not os.getenv("DZEN_REQUIRE_CHROMIUM"),
    reason="Не установлен дополнительный requirements-playwright.txt",
)


def test_save_reload_reopen_and_compare(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    article = assemble(db, cfg, 1)
    target = draft_folder(tmp_path, article)
    publisher: Publisher = DzenPublisher(Mode.DRAFT, local_editor=True, screenshots=True)
    receipt = publisher.publish(article, media_root=tmp_path, scheduled_at=None)
    assert receipt.state == "local_draft" and receipt.external_id.startswith("mock:")
    assert json.loads((target / "draft.json").read_bytes()) == document(article, "")
    for image in article.images:
        assert (target / (image.role + ".webp")).read_bytes() == (
            tmp_path / image.path
        ).read_bytes()
    shots = tmp_path / "studio-shots" / article.key / article.fingerprint
    with Image.open(shots / "desktop.png") as screen:
        assert screen.width == 1360 and screen.height > 1000
    with Image.open(shots / "mobile.png") as screen:
        assert screen.width == 390 and screen.height > 1000

    # Повторный запуск в новом процессе Chromium имеет только путь чтения.
    monkeypatch.setattr(rehearsal, "enter", lambda *a: pytest.fail("Повторное создание"))
    before = {p.name: p.stat().st_mtime_ns for p in target.iterdir()}
    assert publisher.publish(article, media_root=tmp_path, scheduled_at=None) == receipt
    assert {p.name: p.stat().st_mtime_ns for p in target.iterdir()} == before
    for name in ("draft.json", "cover.webp", "detail.webp", "preview.html"):
        path = target / name
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with pytest.raises(Blocked, match="отличается"):
            publisher.publish(article, media_root=tmp_path, scheduled_at=None)
        assert path.read_bytes() == original + b" "
        path.write_bytes(original)
    assert not db.execute("SELECT 1 FROM publications").fetchone()
    assert not db.execute("SELECT 1 FROM usage").fetchone()


def test_dry_run_list_sources_and_scheduled_preview(db: Connection, tmp_path: Path):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    article = replace(assemble(db, cfg, 2), schema_version=2)
    assert any(b.kind == "list_item" for b in article.blocks)
    now = datetime(2030, 3, 10, 20, 45, tzinfo=UTC)
    when = now + timedelta(hours=1)
    publisher = DzenPublisher(now=int(now.timestamp()))
    receipt = publisher.publish(article, media_root=tmp_path, scheduled_at=when)
    assert receipt.state == "dry_run"
    assert not (tmp_path / "studio-drafts").exists()
    assert not (tmp_path / "handoff").exists()
    assert not db.execute("SELECT 1 FROM publications").fetchone()


def test_read_only_rehearsal_does_not_prepare_an_edition(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    demo(db, Settings(tmp_path, demo=True))
    monkeypatch.setattr("dzen.studio.check.ROOT", tmp_path / "isolated")
    report = check_original(tmp_path, 1, demo=True, screenshots=False)
    assert not report["already_saved"] and not report["external_changes"]
    assert report["images"] == 2 and report["sample_destination"] == "example.org"
    assert Path(report["preview"]).is_relative_to(tmp_path / "isolated")
    assert not db.execute("SELECT 1 FROM editions").fetchone()
    assert not db.execute("SELECT 1 FROM publications").fetchone()
    with pytest.raises(Blocked):
        check_original(tmp_path, 1, demo=False, screenshots=False)


def test_reopen_after_simulated_time_without_creating_a_second_draft(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    original = ed.prepare(db, cfg, 1, at=NOW)
    when = NOW + 7200

    def run(now: int, scheduled: int):
        return studio.run(
            db, cfg, 1, 1, Mode.DRAFT, local_editor=True, now=now, simulate_at=scheduled
        )

    first = run(NOW, when)
    monkeypatch.setattr(rehearsal, "enter", lambda *a: pytest.fail("Повторное создание"))
    assert run(when + 1, when) == first
    with pytest.raises(Blocked, match="отличается"):
        run(when + 1, when + 7200)
    assert len(list(tmp_path.rglob("draft.json"))) == 1
    assert ed.get(db, 1) == original
    assert not rel.calendar(db, NOW, NOW + rel.YEAR)


def test_swapped_preview_images_fail_even_if_sizes_match(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    article = assemble(db, cfg, 1)

    def swapped(*args, **kwargs):
        return reader(*args, **kwargs).replace(b'src="cover.webp"', b'src="detail.webp"')

    monkeypatch.setattr(rehearsal, "reader", swapped)
    with pytest.raises(Blocked, match="перепутаны"):
        DzenPublisher(Mode.DRAFT, local_editor=True).publish(
            article, media_root=tmp_path, scheduled_at=None
        )
    assert not draft_folder(tmp_path, article).exists()


def test_changed_editor_stops_before_save(
    db: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    article = assemble(db, cfg, 1)
    changed = tmp_path / "changed.html"
    # Две одинаковые кнопки должны привести к безопасному отказу строгого локатора.
    changed.write_text(
        '<meta charset="utf-8"><button>Создать черновик</button>' * 2, encoding="utf-8"
    )
    monkeypatch.setattr(rehearsal, "EDITOR", changed)
    with pytest.raises(Blocked, match="интерфейс") as error:
        DzenPublisher(Mode.DRAFT, local_editor=True).publish(
            article, media_root=tmp_path, scheduled_at=None
        )
    assert str(tmp_path) not in str(error.value)
    assert not draft_folder(tmp_path, article).exists()


def test_copy_controls_in_chromium_with_stub_clipboard(db: Connection, tmp_path: Path):
    from playwright.sync_api import sync_playwright

    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    article = assemble(db, cfg, 2)
    html = tmp_path / "reader.html"
    for image in article.images:
        (tmp_path / f"{image.role}.webp").write_bytes((tmp_path / image.path).read_bytes())
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(offline=True, service_workers="block")
        page.set_default_timeout(4000)
        page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {value: {
          writeText: async text => {window.copied = text;},
          write: async ([item]) => {
            window.copied = await (await item.getType('text/plain')).text();
            window.rich = await (await item.getType('text/html')).text();
          }
        }});""")
        for version in (1, 2):
            html.write_bytes(reader(replace(article, schema_version=version), mock=False))
            page.goto(html.as_uri())
            for key, text in (
                ("title", article.title),
                ("cover", article.images[0].alt),
                ("detail", article.images[1].alt),
                ("url", article.blocks[-1].url),
            ):
                page.locator(f'[data-copy="{key}"]').click()
                assert page.evaluate("window.copied") == text
            page.locator('[data-copy="body"]').click()
            page.wait_for_function("() => Boolean(window.rich)")
            plain, rich = page.evaluate("[window.copied, window.rich]")
            assert article.title not in plain and "Скопировать" not in rich
            assert "<h2>" in rich and "<ul>" in rich and "<li>" in rich
            assert plain.count("[Вставить ") == 2 and "<img" not in rich
            assert ("<blockquote>" in rich) == (version == 1)
            assert all(b.url in plain for b in article.blocks if b.url)
            assert all(b.text in plain for b in article.blocks if b.kind not in ("image", "quote"))
            assert "utm_content=" in rich and "utm_source=dzen" in rich
        browser.close()


def test_telegram_to_chromium_then_separate_manual_handoff(db: Connection, tmp_path: Path):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    ed.prepare(db, cfg, 1, at=NOW)
    ed.decide(db, cfg, 1, 1, True, NOTE, at=NOW)
    queued = rel.schedule_release(db, cfg, 1, 2, NOW + 7200, at=NOW)
    chat = Chat(db, cfg)

    async def click():
        await chat.send("/start")
        await press(chat, "pubs")
        await press(chat, "card:1:pubs:0")
        await press(chat, "rehearsal:1:3")
        await press(chat, "localdraft:1:3")

    asyncio.run(click())
    assert not list(tmp_path.rglob("draft.json"))
    setting(db, cfg, 1, "mode", "running")
    assert step(db, cfg, at=NOW) == "done"
    assert studio.checks(db, 1, 3)[0]["state"] == "done"
    assert len(list(tmp_path.rglob("draft.json"))) == 1
    shown = execute(arguments().parse_args(["--demo", "show", "1"]), db, cfg)
    relative = shown["local_checks"][0]["preview"]
    assert relative.startswith("studio-drafts/") and (tmp_path / relative).is_file()
    asyncio.run(press(chat, "rehearsal:1:3"))
    assert relative in chat.panel.text and str(cfg.home) not in chat.panel.text
    assert ed.get(db, 1) == queued
    assert step(db, cfg, at=NOW + 7199) == "idle"
    assert step(db, cfg, at=NOW + 7200) == "handoff"
    done = ed.get(db, 1)
    assert done["adapter"] == "manual" and done["external_id"].startswith("local:")
    assert done["url"] is done["published"] is None
    assert not chat.transport.methods("sendDocument")
    assert not db.execute("SELECT 1 FROM usage").fetchone()


def test_studio_work_during_pause_is_scoped_to_rehearsals(db: Connection, tmp_path: Path):
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    source = ed.prepare(db, cfg, 1)
    enqueue(db, "produce", "reserved", {"slot": "reserved"}, 1)
    before = db.execute("SELECT * FROM jobs WHERE kind='produce'").fetchone()
    parser = arguments()
    check = parser.parse_args(["publisher", "1", "1", "--enqueue", "now"])
    execute(check, db, cfg)
    command = parser.parse_args(["studio-work"])
    assert execute(command, db, cfg) == {"local_check": "done", "external_changes": False}
    assert execute(command, db, cfg)["local_check"] == "idle"
    assert before == db.execute("SELECT * FROM jobs WHERE kind='produce'").fetchone()
    assert ed.get(db, 1) == source
    assert not (tmp_path / "studio-drafts").exists()
    setting(db, cfg, 1, "mode", "emergency")
    with pytest.raises(Blocked, match="аварийную"):
        execute(command, db, cfg)
