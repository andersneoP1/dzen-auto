"""Publisher для настоящей Студии и долговечный журнал до каждого внешнего эффекта.

Неопределённая операция никогда не создаёт второй черновик и не повторяет submit.
Сетевые действия выполняются вне транзакций SQLite.
"""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection, Row
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..config import Settings
from ..publishing import PreparedArticle, Receipt
from ..queue import Blocked
from ..runtime.instance import Instance
from .browser import chromium
from .document import validate
from .live_browser import StudioUI, channel_url, editor_url, public_url, selectors
from .login import PROFILE

if TYPE_CHECKING:
    from playwright.sync_api import Page


@dataclass(frozen=True)
class LiveOptions:
    channel_id: str
    headless: bool = False
    selector_file: Path | None = None

    @classmethod
    def configured(cls, cfg: Settings) -> "LiveOptions":
        if cfg.demo or not cfg.dzen_publish_enabled:
            raise Blocked("Реальная отправка выключена. Нужен DA_DZEN_PUBLISH_ENABLED=1")
        channel_url(cfg.dzen_channel_id)
        selectors(cfg.dzen_selectors)  # Ошибка конфигурации до создания операции.
        return cls(cfg.dzen_channel_id, cfg.dzen_headless, cfg.dzen_selectors)


@contextmanager
def session(options: LiveOptions) -> Iterator["Page"]:
    if PROFILE.resolve() != PROFILE or not PROFILE.is_dir():
        raise Blocked("Сначала выполните ручной вход: python -m dzen.studio login")
    # Тот же mutex берёт login. Chromium не открывает профиль в двух процессах.
    with Instance(PROFILE.parent, "studio-browser"), chromium() as engine:
        context = engine.launch_persistent_context(
            PROFILE,
            headless=options.headless,
            accept_downloads=False,
            viewport={"width": 1440, "height": 1000},
        )
        try:
            context.grant_permissions(
                ["clipboard-read", "clipboard-write"], origin="https://dzen.ru"
            )
            page = context.new_page()
            page.set_default_timeout(15000)
            yield page
        finally:
            context.close()


@dataclass
class LivePublisher:
    db: Connection
    options: LiveOptions
    approved_hash: str
    # Проверка свежего допуска/аварийного стопа непосредственно перед submit.
    before_submit: Callable[[], None] = lambda: None

    def operation(self, article: PreparedArticle) -> Row | None:
        row = self.db.execute(
            "SELECT * FROM studio_operations WHERE pub_key=?", (article.key,)
        ).fetchone()
        if row and (
            row["fingerprint"] != article.fingerprint
            or row["channel_id"] != self.options.channel_id
        ):
            raise Blocked("У этой статьи уже есть операция с другой версией или каналом")
        return row

    def record(self, article: PreparedArticle, phase: str, **values: str | int) -> Row:
        if not values.keys() <= {"editor_url", "public_url", "submitted", "published"}:
            raise ValueError("Поле операции Студии")
        with self.db:
            fields = "".join(f",{name}=?" for name in values)
            self.db.execute(
                f"UPDATE studio_operations SET phase=?,updated=?{fields} "
                "WHERE pub_key=? AND fingerprint=? AND channel_id=?",
                (
                    phase,
                    int(time.time()),
                    *values.values(),
                    article.key,
                    article.fingerprint,
                    self.options.channel_id,
                ),
            )
        operation = self.operation(article)
        if operation is None:
            raise Blocked("Журнал операции отсутствует")
        return operation

    def preflight(self, article: PreparedArticle, root: Path) -> dict[str, bytes]:
        if self.db.in_transaction:
            raise Blocked("Завершите транзакцию до открытия Студии")
        if article.demo or self.approved_hash != article.fingerprint:
            raise Blocked("Нужен согласованный рабочий материал, демонстрация не отправляется")
        channel_url(self.options.channel_id)
        for block in article.blocks:
            if block.url and (urlsplit(block.url).hostname or "").lower() in (
                "example.org",
                "example.com",
                "example.net",
            ):
                raise Blocked("Замените учебную ссылку и повторно согласуйте выпуск")
        data = validate(article, root)
        self.before_submit()
        return data

    def publish(
        self,
        article: PreparedArticle,
        *,
        media_root: Path,
        scheduled_at: datetime | None,
        draft_only: bool = False,
    ) -> Receipt:
        data = self.preflight(article, media_root)
        if scheduled_at and (
            scheduled_at.utcoffset() is None or scheduled_at.timestamp() > time.time() + 1
        ):
            raise Blocked("Будущий срок выполняет локальная очередь при наступлении даты")
        with Instance(media_root, "studio-publish"):
            operation = self.operation(article)
            if operation is None:
                with session(self.options) as page:
                    ui = StudioUI(
                        page, self.options.channel_id, selectors(self.options.selector_file)
                    )
                    ui.goto(channel_url(self.options.channel_id))
                    ui.one("create")
                    if page.get_by_text(article.title, exact=True).filter(visible=True).count():
                        raise Blocked("В Студии уже виден материал с этим заголовком. Сверьте его")
                    with self.db:
                        self.db.execute(
                            "INSERT INTO studio_operations"
                            "(pub_key,fingerprint,channel_id,phase,updated) "
                            "VALUES(?,?,?,'creating',?)",
                            (
                                article.key,
                                article.fingerprint,
                                self.options.channel_id,
                                int(time.time()),
                            ),
                        )
                    # Сбой между create и записью URL оставляет creating.
                    # Повторный запуск требует привязать найденный черновик.
                    url = ui.create()
                    operation = self.record(article, "editing", editor_url=url)
                    return self.fill_and_send(ui, article, data, operation, draft_only)
            if not operation["editor_url"]:
                raise Blocked(
                    "Создание было прервано. Найдите черновик и выполните attach-draft; "
                    "второй черновик автоматически не создаётся"
                )
            if operation["phase"] == "published":
                return Receipt(
                    operation["editor_url"],
                    "published",
                    operation["public_url"],
                    operation["published"],
                )
            with session(self.options) as page:
                ui = StudioUI(page, self.options.channel_id, selectors(self.options.selector_file))
                if operation["phase"] in {"submitting", "submitted", "published"}:
                    return self.observe(ui, article, operation)
                ui.goto(editor_url(operation["editor_url"], self.options.channel_id))
                return self.fill_and_send(ui, article, data, operation, draft_only)

    def fill_and_send(
        self,
        ui: StudioUI,
        article: PreparedArticle,
        data: dict[str, bytes],
        operation: Row,
        draft_only: bool,
    ) -> Receipt:
        if operation["phase"] == "editing":
            ui.fill(article, data)
            images = ui.saved(article, operation["editor_url"])
            operation = self.record(article, "ready")
        else:
            images = ui.saved(article, operation["editor_url"])
        if draft_only:
            return Receipt(operation["editor_url"], "draft")
        ui.open_confirmation(images[0])
        self.before_submit()
        # Commit идёт ДО click, а не после ответа. Ни одно восстановление
        # состояния submitting не имеет права повторить эту кнопку.
        operation = self.record(article, "submitting", submitted=int(time.time()))
        ui.submit()
        operation = self.record(article, "submitted")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if ui.locate_public():
                break
            ui.page.wait_for_timeout(500)
        return self.observe(ui, article, operation, navigate=False)

    def observe(
        self,
        ui: StudioUI,
        article: PreparedArticle,
        operation: Row,
        *,
        navigate: bool = True,
    ) -> Receipt:
        if navigate:
            ui.goto(editor_url(operation["editor_url"], self.options.channel_id))
        link = operation["public_url"] or ui.locate_public()
        if not link:
            # Статья может ждать модерации, а ответ click мог потеряться.
            # Без ссылки состояние остаётся неопределённым; submit не повторяется.
            raise Blocked("Результат отправки пока не подтверждён. Выполните recover позже")
        link = public_url(link)
        published = ui.public_evidence(link, article)
        self.record(article, "submitted", public_url=link)
        now = int(time.time())
        if published is None:
            return Receipt(operation["editor_url"], "processing", url=link)
        if not article.created // 60 <= published // 60 <= now // 60:
            raise Blocked("Дата публичной статьи не соответствует этому материалу")
        self.record(article, "published", public_url=link, published=published)
        return Receipt(operation["editor_url"], "published", url=link, published_at=published)

    def lookup(self, article: PreparedArticle, *, media_root: Path) -> Receipt:
        self.preflight(article, media_root)
        with Instance(media_root, "studio-publish"):
            operation = self.operation(article)
            if not operation or not operation["editor_url"]:
                raise Blocked("Нет адреса черновика. Нужна ручная привязка attach-draft")
            if operation["phase"] == "published":
                return Receipt(
                    operation["editor_url"],
                    "published",
                    operation["public_url"],
                    operation["published"],
                )
            operation = self.record(article, operation["phase"])
            with session(self.options) as page:
                ui = StudioUI(page, self.options.channel_id, selectors(self.options.selector_file))
                ui.goto(editor_url(operation["editor_url"], self.options.channel_id))
                if operation["phase"] in {"creating", "editing", "ready"}:
                    if operation["phase"] == "editing":
                        ui.fill(article, validate(article, media_root))
                    ui.saved(article, operation["editor_url"])
                    self.record(article, "ready")
                    return Receipt(operation["editor_url"], "draft")
                return self.observe(ui, article, operation, navigate=False)

    def attach(self, article: PreparedArticle, url: str, *, link: str = "") -> None:
        """Явная привязка владельцем после сбоя; не открывает браузер и не отправляет."""
        url = editor_url(url, self.options.channel_id)
        link = public_url(link) if link else ""
        with Instance(self.db_home(), "studio-publish"):
            operation = self.operation(article)
            if not operation or operation["phase"] == "published":
                raise Blocked("Нет незавершённой операции для привязки")
            if operation["editor_url"] and operation["editor_url"] != url:
                raise Blocked("Операция уже привязана к другому черновику")
            link = link or operation["public_url"]
            phase = "submitted" if link else operation["phase"]
            if phase == "creating":
                phase = "editing"
            self.record(article, phase, editor_url=url, public_url=link)

    def forget_empty_creation(self, article: PreparedArticle, after: Callable[[], Row]) -> Row:
        """Сброс и возврат карточки выполняются под одним mutex и одной транзакцией."""
        with Instance(self.db_home(), "studio-publish"), self.db:
            operation = self.operation(article)
            if (
                not operation
                or operation["phase"] != "creating"
                or operation["editor_url"]
                or operation["public_url"]
            ):
                raise Blocked("Сбрасывается только создание без известного адреса черновика")
            self.db.execute("DELETE FROM studio_operations WHERE pub_key=?", (article.key,))
            return after()

    def db_home(self) -> Path:
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        if not path:
            raise Blocked("Операции публикации требуют постоянную SQLite БД")
        return Path(path).parent
