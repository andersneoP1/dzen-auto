"""Только видимый вход владельца. Адаптеру материалов этот профиль не передаётся."""

import re
from enum import StrEnum
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..config import ROOT
from ..queue import Blocked
from ..runtime.instance import Instance
from .browser import chromium

if TYPE_CHECKING:
    from playwright.sync_api import Page

# Ссылка «Студию» со страницы https://dzen.ru/help/ru/channel/article.html.
# Короткий адрес /studio сам по себе может оставить владельца вне кабинета.
STUDIO = "https://dzen.ru/media/zen/login"
PROFILE = ROOT / "local" / "studio-profile"


class Access(StrEnum):
    SIGN_IN = "Войдите самостоятельно и откройте нужный канал."
    CHALLENGE = "Проверку площадки проходит владелец. Действия остановлены."
    UNKNOWN = "Доступ не подтверждён. Проверьте раздел Студии и подключение."
    READY = "Студия доступна. Проверьте выбранный канал. Редактор не открывался."


def access(page: "Page") -> Access:
    """Только признаки видимой навигации. Не читаем поля, имя канала и материалы."""
    url = urlsplit(page.url)
    if url.scheme != "https" or url.netloc not in ("dzen.ru", "www.dzen.ru", "studio.dzen.ru"):
        return Access.SIGN_IN

    def visible(pattern: str) -> bool:
        return page.get_by_text(re.compile(pattern, re.I)).filter(visible=True).count() > 0

    if visible(r"^(Я не робот|Подтвердите, что вы не робот|Проверка безопасности)"):
        return Access.CHALLENGE
    if visible(r"^(Войти|Войти в (аккаунт|Дзен|Студию)|Выберите канал|Войти через VK ID)$"):
        return Access.SIGN_IN
    if not (
        (url.path + "/").startswith(("/profile/editor/", "/studio/"))
        or url.netloc == "studio.dzen.ru"
    ) or not re.search("студи[яи]", page.title(), re.I):
        return Access.UNKNOWN
    sections = ("Главное", "Статистика", "Комментарии", "Монетизация", "Черновики")
    if visible("^Публикации$") and sum(visible(f"^{name}$") for name in sections) >= 2:
        return Access.READY
    return Access.UNKNOWN


def login(*, check: bool = False) -> Access:
    if PROFILE.resolve() != PROFILE:
        raise Blocked("Каталог профиля не должен указывать в другое место")
    with Instance(PROFILE.parent, "studio-browser"), chromium() as engine:
        from playwright.sync_api import Error

        context = engine.launch_persistent_context(
            PROFILE, headless=False, no_viewport=True, accept_downloads=False
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(STUDIO, wait_until="domcontentloaded", timeout=45000)
            deadline = monotonic() + 30
            previous: Access | None = None
            while context.pages:
                try:
                    page = context.pages[-1]
                    observed = access(page)
                    page.wait_for_timeout(1000)
                except Error:
                    if not context.pages:
                        break
                    if page.is_closed():
                        continue
                    raise
                if observed != previous:
                    print(observed.value, flush=True)
                elif observed == Access.READY and check:
                    return observed
                previous = observed
                if check and (monotonic() >= deadline or observed == Access.CHALLENGE):
                    break
            return previous or Access.UNKNOWN
        finally:
            context.close()
