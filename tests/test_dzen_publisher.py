from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from sqlite3 import Connection

import pytest

from dzen.config import Settings
from dzen.pipeline import demo
from dzen.publishing import Block, PreparedArticle, Publisher, Receipt, assemble
from dzen.queue import Blocked
from dzen.runtime.instance import Instance
from dzen.studio import DzenPublisher, Mode
from dzen.studio.document import schedule_text, validate
from dzen.studio.publisher import draft_folder


@pytest.fixture
def prepared(db: Connection, tmp_path: Path) -> PreparedArticle:
    cfg = Settings(tmp_path, demo=True)
    demo(db, cfg)
    return assemble(db, cfg, 1)


def test_modes_are_closed_before_any_side_effect(tmp_path: Path, prepared: PreparedArticle):
    assert DzenPublisher().mode == Mode.DRY_RUN
    for publisher in (
        DzenPublisher(Mode.PUBLISH, approved_hash=prepared.fingerprint),
        DzenPublisher(Mode.PUBLISH, local_editor=True),
        DzenPublisher(Mode.DRAFT, approved_hash=prepared.fingerprint),
        DzenPublisher(Mode.MANUAL, approved_hash=prepared.fingerprint, local_editor=True),
        DzenPublisher(Mode.MANUAL, approved_hash="other"),
        DzenPublisher("unknown"),
    ):
        with pytest.raises(Blocked):
            publisher.publish(prepared, media_root=tmp_path, scheduled_at=None)
    assert not (tmp_path / "studio-drafts").exists()
    assert not (tmp_path / "handoff").exists()


def test_manual_does_not_need_a_browser(
    tmp_path: Path, prepared: PreparedArticle, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("dzen.studio.publisher.rehearse", lambda *a, **k: pytest.fail("Chromium"))
    publisher: Publisher = DzenPublisher(Mode.MANUAL, approved_hash=prepared.fingerprint)
    assert publisher.publish(prepared, media_root=tmp_path, scheduled_at=None) == Receipt(
        "local:" + prepared.key, "draft"
    )
    assert len(list((tmp_path / "handoff").rglob("preview.html"))) == 1


def test_no_silent_substitution_of_materials(tmp_path: Path, prepared: PreparedArticle):
    first, second = prepared.images
    cta = prepared.blocks[-1]
    blocks = prepared.blocks[:-1]
    assert set(validate(prepared, tmp_path)) == {"cover.webp", "detail.webp"}
    for article in (
        replace(prepared, key="../outside"),
        replace(prepared, schema_version=3),
        replace(prepared, title="Ссылка https://example.org"),
        replace(prepared, title="Ссылка WWW.example.org"),
        replace(prepared, title="x" * 141),
        replace(prepared, description="private@example.org"),
        replace(prepared, images=(first,)),
        replace(prepared, images=(first, first)),
        replace(prepared, images=(replace(first, width=first.width + 1), second)),
        replace(prepared, images=(replace(first, license=""), second)),
        replace(prepared, images=(replace(first, alt=""), second)),
        replace(prepared, images=(replace(first, path="../cover.webp"), second)),
        replace(prepared, images=(replace(first, origin="cloudflare"), second)),
        replace(prepared, blocks=blocks),
        replace(prepared, blocks=(*blocks, cta, cta)),
        replace(prepared, blocks=(*blocks, Block("cta", "Тест", "javascript:void(0)"))),
        replace(prepared, blocks=(*blocks, replace(cta, url="https://example.org"))),
        replace(prepared, blocks=(*blocks, replace(cta, url=cta.url + "&utm_source=other"))),
        replace(prepared, blocks=(*blocks, replace(cta, url=cta.url.replace("dzen", "another")))),
        replace(prepared, blocks=(*blocks, replace(cta, url=cta.url + "&%74oken=forbidden"))),
    ):
        with pytest.raises(Blocked):
            validate(article, tmp_path)
    (tmp_path / first.path).write_bytes(b"changed")
    with pytest.raises(Blocked, match="изменился"):
        validate(prepared, tmp_path)


def test_moscow_schedule_is_only_a_local_setting():
    now = datetime(2030, 3, 10, 20, 45, tzinfo=UTC)
    stamp = int(now.timestamp())
    assert schedule_text(None, stamp) == ""
    assert schedule_text(now + timedelta(hours=1), stamp) == "2030-03-11T00:45:00"
    assert schedule_text(now + timedelta(days=365), stamp) == "2031-03-10T23:45:00"
    for invalid in (
        now.replace(tzinfo=None) + timedelta(days=1),
        now + timedelta(seconds=3599),
        now + timedelta(days=365, seconds=1),
    ):
        with pytest.raises(Blocked):
            schedule_text(invalid, stamp)


def test_interrupted_staging_and_exclusive_writer(
    tmp_path: Path, prepared: PreparedArticle, monkeypatch: pytest.MonkeyPatch
):
    target = draft_folder(tmp_path, prepared)
    publisher = DzenPublisher(Mode.DRAFT, local_editor=True)

    def interrupted(article, images, when, folder, **kwargs):
        assert kwargs["create"]
        (folder / "draft.json").write_text("unfinished")
        raise KeyboardInterrupt

    monkeypatch.setattr("dzen.studio.publisher.rehearse", interrupted)
    with Instance(target.parent, "local-editor"), pytest.raises(Blocked):
        publisher.publish(prepared, media_root=tmp_path, scheduled_at=None)
    with pytest.raises(KeyboardInterrupt):
        publisher.publish(prepared, media_root=tmp_path, scheduled_at=None)
    assert not target.exists() and not list(target.parent.rglob("draft.json"))


def test_failed_capture_does_not_leave_empty_file(tmp_path: Path):
    from dzen.studio.rehearsal import save_shot

    class LostPage:
        def screenshot(self, **kw):
            raise TimeoutError

    shot = tmp_path / "desktop.png"
    with pytest.raises(TimeoutError):
        save_shot(LostPage(), shot, full=True)
    assert not shot.exists()
