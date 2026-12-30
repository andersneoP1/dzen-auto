"""Общие условия запуска Playwright. Основная очередь работает и без зависимости."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from ..queue import Blocked

if TYPE_CHECKING:
    from playwright.sync_api import BrowserType


@contextmanager
def chromium() -> Iterator["BrowserType"]:
    debug = os.getenv("DEBUG", "")
    if os.getenv("PWDEBUG") or "pw" in debug or "*" in debug:
        raise Blocked("Для проверки отключите отладочную запись Playwright")
    try:
        from playwright.sync_api import Error, sync_playwright
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
    except ImportError:
        raise Blocked("Установите Playwright и Chromium через studio_install.bat") from None
    try:
        with sync_playwright() as pw:
            yield pw.chromium
    except PlaywrightTimeout:
        raise Blocked("Истекло время ожидания. Проверьте страницу и элементы редактора") from None
    except Error:
        # Сообщения драйвера могут содержать адрес страницы или фрагменты текста.
        raise Blocked(
            "Проверьте установку Chromium, доступ к профилю и интерфейс редактора"
        ) from None
