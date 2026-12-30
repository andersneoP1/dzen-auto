"""Маршрутизация Publisher. Авторизованный браузер здесь никогда не используется."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory

from ..automation.adapters import ManualPublisher
from ..automation.editions import seconds
from ..publishing import PreparedArticle, Receipt
from ..queue import Blocked
from ..runtime.instance import Instance
from .document import schedule_text, validate
from .rehearsal import rehearse


class Mode(StrEnum):
    DRY_RUN = "DRY_RUN"
    DRAFT = "DRAFT"
    MANUAL = "MANUAL"
    PUBLISH = "PUBLISH"


def permitted(mode: Mode, *, local_editor: bool) -> None:
    if mode == Mode.PUBLISH:
        raise Blocked("PUBLISH отключён. Нет подтверждённого способа и допуска на публикацию")
    if mode == Mode.DRAFT and local_editor is not True:
        raise Blocked("Запись в Студию не подтверждена. Для макета явно выберите --local-editor")
    if mode not in (Mode.DRY_RUN, Mode.DRAFT, Mode.MANUAL) or (
        mode == Mode.MANUAL and local_editor
    ):
        raise Blocked("Неверное сочетание режима и редактора")


def relative_draft(key: str, fingerprint: str) -> Path:
    return Path("studio-drafts") / key / fingerprint


def draft_folder(root: Path, article: PreparedArticle) -> Path:
    return root / relative_draft(article.key, article.fingerprint)


@dataclass(frozen=True)
class DzenPublisher:
    """DRY_RUN временный. DRAFT требует явного выбора макета. MANUAL выдаёт пакет автору."""

    mode: Mode = Mode.DRY_RUN
    approved_hash: str = ""
    local_editor: bool = False
    output_root: Path | None = None
    screenshots: bool = False
    now: int | None = None

    def publish(
        self, article: PreparedArticle, *, media_root: Path, scheduled_at: datetime | None
    ) -> Receipt:
        permitted(self.mode, local_editor=self.local_editor)
        if self.mode == Mode.MANUAL:
            if self.approved_hash != article.fingerprint:
                raise Blocked("Нет согласования этой версии")
            validate(article, media_root)
            return ManualPublisher(self.approved_hash).publish(
                article, media_root=media_root, scheduled_at=scheduled_at
            )
        images = validate(article, media_root)
        if self.mode == Mode.DRY_RUN:
            when = schedule_text(scheduled_at, seconds(self.now))
            with TemporaryDirectory() as temp:
                rehearse(article, images, when, Path(temp), create=True)
            return Receipt("dry-run:" + article.key, "dry_run")

        root = (self.output_root or media_root).resolve()
        target = draft_folder(root, article)
        shots = (
            root / "studio-shots" / article.key / article.fingerprint if self.screenshots else None
        )
        if target.resolve() != target or (shots and shots.resolve() != shots):
            raise Blocked("Каталог макета должен находиться в рабочей папке")
        # Два запуска с одной версией не могут одновременно начать создание.
        with Instance(target.parent, "local-editor"):
            saved = target.exists()
            when = schedule_text(scheduled_at, seconds(self.now), reopening=saved)
            if saved:
                rehearse(article, images, when, target, create=False, shots=shots)
            else:
                with TemporaryDirectory(dir=target.parent) as temp:
                    staging = Path(temp) / "draft"
                    staging.mkdir()
                    rehearse(article, images, when, staging, create=True, shots=shots)
                    staging.rename(target)
        return Receipt(f"mock:{article.key}:{article.fingerprint}", "local_draft")
