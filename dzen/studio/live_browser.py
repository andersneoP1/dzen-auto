"""Реальная Студия: только UI, штатный буфер обмена и чтение публичного DOM."""

import base64
import json
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from PIL import Image

from ..publishing import PreparedArticle
from ..queue import Blocked
from .live_document import SNAPSHOT, compact, render, verify_snapshot

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

DEFAULTS = {
    "create": 'button:text-matches("^(Создать|Создать публикацию|Добавить публикацию)$", "i"), '
    'button[aria-label="Создать"], button[aria-label="Добавить"]',
    "article": "text=/^(Написать статью|Статья|Создать статью)$/",
    "title": '[contenteditable="true"]:visible >> nth=0',
    "body": '[contenteditable="true"]:visible >> nth=1',
    "publish": 'button:text-is("Опубликовать")',
    "dialog": '[role="dialog"]',
    "confirm": 'button:text-matches("^(Опубликовать|Опубликовать сейчас)$", "i")',
    "cover_preview": "img",
    "public_link": 'a[href*="dzen.ru/a/"], a[href^="/a/"]',
    "public_title": "h1",
    "public_body": '[itemprop="articleBody"], article:not(:has([itemprop="articleBody"]))',
}


def selectors(path: Path | None) -> dict[str, str]:
    result = DEFAULTS.copy()
    if path is None:
        return result
    try:
        overrides = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Blocked("Не удалось прочитать DA_DZEN_SELECTORS") from None
    if (
        not isinstance(overrides, dict)
        or not overrides.keys() <= DEFAULTS.keys()
        or any(not isinstance(v, str) or not v.strip() for v in overrides.values())
    ):
        raise Blocked("JSON селекторов содержит неизвестные имена или пустые значения")
    return result | overrides


def channel_url(channel: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,128}", channel):
        raise Blocked("Укажите DA_DZEN_CHANNEL_ID из адреса Студии нужного канала")
    return f"https://dzen.ru/profile/editor/id/{channel}"


def editor_url(url: str, channel: str) -> str:
    prefix = channel_url(channel)
    if not re.fullmatch(re.escape(prefix) + r"/edit/[A-Za-z0-9_-]{6,128}/?", url):
        raise Blocked("Адрес черновика не относится к выбранному каналу")
    return url.rstrip("/")


def public_url(url: str) -> str:
    match = re.fullmatch(
        r"https://(?:www\.)?dzen\.ru/a/([A-Za-z0-9_-]{6,128})/?(?:\?[^#\s]*)?", url
    )
    if not match:
        raise Blocked("Студия не вернула публичную ссылку на статью")
    return "https://dzen.ru/a/" + match[1]


def image_identity(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    path = parts.path.rsplit("/", 1)
    # CDN меняет последний компонент (orig, scale_…); идентификатор файла остаётся.
    identity = path[0] if path[-1] == "orig" or path[-1].startswith("scale_") else parts.path
    return parts.hostname or "", identity


class StudioUI:
    def __init__(self, page: "Page", channel: str, rules: dict[str, str]):
        self.page, self.channel, self.rules = page, channel, rules

    def guard(self) -> None:
        parts = urlsplit(self.page.url)
        if parts.scheme != "https" or parts.netloc not in ("dzen.ru", "www.dzen.ru"):
            raise Blocked("Нужен ручной вход: python -m dzen.studio login")
        challenges = self.page.locator(
            'iframe[src*="captcha"]:visible, input[name="captcha"]:visible'
        )
        messages = self.page.get_by_text(
            re.compile(
                r"^(Я не робот|Подтвердите, что вы не робот|Проверка безопасности|"
                r"Войти через VK ID|Войти в Дзен|Войти в Студию)$",
                re.I,
            )
        ).filter(visible=True)
        if challenges.count() or messages.count():
            raise Blocked("Площадка требует ручного входа или проверки. Автоматизация остановлена")

    def one(self, name: str, scope=None) -> "Locator":
        self.guard()
        found = (scope or self.page).locator(self.rules[name]).filter(visible=True)
        found.first.wait_for(state="visible")
        if found.count() != 1:
            raise Blocked(f"Неоднозначный элемент Студии: {name}. Проверьте JSON селекторов")
        return found

    def goto(self, url: str) -> None:
        self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        self.guard()

    def fields(self) -> tuple["Locator", "Locator"]:
        # Значения по умолчанию описывают два поля редактора. При изменении DOM
        # выбираем явные селекторы, вместо догадок о третьем contenteditable.
        if self.rules["title"] == DEFAULTS["title"] and self.rules["body"] == DEFAULTS["body"]:
            self.page.locator('[contenteditable="true"]:visible').nth(1).wait_for()
            if self.page.locator('[contenteditable="true"]:visible').count() != 2:
                raise Blocked("Структура редактора изменилась. Укажите title и body в JSON")
        return self.one("title"), self.one("body")

    def create(self) -> str:
        self.goto(channel_url(self.channel))
        path = urlsplit(self.page.url).path.rstrip("/")
        base = urlsplit(channel_url(self.channel)).path
        if path != base and not path.startswith(base + "/"):
            raise Blocked("Студия переключила канал. Создание остановлено")
        self.one("create").click()
        self.one("article").click()
        self.fields()
        return editor_url(self.page.url, self.channel)

    def clipboard(self, *, html: str = "", text: str = "", png: bytes = b"") -> None:
        self.guard()
        self.page.evaluate(
            """async data => {
          const contents = data.png ? {'image/png': new Blob([
            Uint8Array.from(atob(data.png), ch => ch.charCodeAt(0))], {type:'image/png'})} : {
            'text/html': new Blob([data.html], {type:'text/html'}),
            'text/plain': new Blob([data.text], {type:'text/plain'})};
          await navigator.clipboard.write([new ClipboardItem(contents)]);
        }""",
            {"html": html, "text": text, "png": base64.b64encode(png).decode()},
        )

    def fill(self, article: PreparedArticle, data: dict[str, bytes]) -> None:
        title, body = self.fields()
        title.fill(article.title)
        document = render(article)
        body.click()
        body.press("ControlOrMeta+a")
        self.clipboard(html=document.html, text=document.text)
        body.press("ControlOrMeta+v")
        for index, image in enumerate(article.images):
            marker = document.markers[index]
            body.get_by_text(marker, exact=True).wait_for()
            # Выделяется только маркер. Реальную вставку и загрузку файла делает
            # Chromium через штатный paste редактора, а не присвоение innerHTML.
            body.evaluate(
                """(root, marker) => {
              const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
              let node;
              while ((node = walker.nextNode())) {
                if (node.textContent === marker) {
                  const range = document.createRange(); range.selectNodeContents(node);
                  const selection = window.getSelection();
                  selection.removeAllRanges(); selection.addRange(range); return;
                }
              }
              throw new Error('Image marker not found');
            }""",
                marker,
            )
            with Image.open(BytesIO(data[image.role + ".webp"])) as opened:
                output = BytesIO()
                opened.convert("RGB").save(output, format="PNG")
            self.clipboard(png=output.getvalue())
            self.page.keyboard.press("ControlOrMeta+v")
            self.wait_snapshot(article, partial=index + 1)
        title.click()  # Потеря фокуса завершает редактирование последнего блока.

    def wait_snapshot(self, article: PreparedArticle, *, partial: int = 0) -> list[str]:
        deadline = monotonic() + 60
        while True:
            self.guard()
            title, body = self.fields()
            actual_title = (
                title.input_value()
                if title.evaluate("node => ['INPUT','TEXTAREA'].includes(node.tagName)")
                else title.inner_text()
            )
            if compact(actual_title) != compact(article.title):
                raise Blocked("Заголовок в Студии отличается от согласованного")
            observed = body.evaluate(SNAPSHOT)
            if partial:
                images = observed["images"]
                if len(images) == partial and all(
                    i["ready"] and i["src"].startswith("https://") for i in images
                ):
                    return [i["src"] for i in images]
            else:
                try:
                    return verify_snapshot(observed, render(article))
                except Blocked:
                    if monotonic() >= deadline:
                        raise
            if monotonic() >= deadline:
                raise Blocked("Редактор не завершил загрузку иллюстрации за 60 секунд")
            self.page.wait_for_timeout(250)

    def saved(self, article: PreparedArticle, url: str) -> list[str]:
        self.wait_snapshot(article)
        # Autosave может быть отложен. Только успешное повторное открытие и
        # полная сверка подтверждают сохранение; одной надписи «Сохранено» мало.
        for attempt in range(3):
            self.page.wait_for_timeout(1500 * (attempt + 1))
            self.goto(editor_url(url, self.channel))
            if editor_url(self.page.url, self.channel) != editor_url(url, self.channel):
                raise Blocked("После открытия изменился идентификатор черновика")
            try:
                return self.wait_snapshot(article)
            except Blocked:
                if attempt == 2:
                    raise
        raise Blocked("Не удалось подтвердить сохранение черновика")

    def open_confirmation(self, cover_src: str) -> None:
        self.one("publish").click()
        dialog = self.one("dialog")
        # Первая иллюстрация статьи — обложка. Проверяем выбранный площадкой
        # файл в предпросмотре, не выбирая случайную миниатюру по координатам.
        images = dialog.locator(self.rules["cover_preview"]).evaluate_all(
            "imgs => imgs.filter(i => i.complete && i.naturalWidth >= 300)"
            ".map(i => i.currentSrc || i.src)"
        )
        if not images or any(image_identity(url) != image_identity(cover_src) for url in images):
            raise Blocked("Обложка в окне выпуска не совпадает с первой иллюстрацией")
        self.one("confirm", dialog)

    def submit(self) -> None:
        self.one("confirm", self.one("dialog")).click()

    def locate_public(self) -> str:
        self.guard()
        if "/a/" in urlsplit(self.page.url).path:
            return public_url(self.page.url)
        links = self.page.locator(self.rules["public_link"]).filter(visible=True)
        urls = set()
        for href in links.evaluate_all("items => items.map(a => a.href)"):
            try:
                urls.add(public_url(href))
            except Blocked:
                continue
        if len(urls) > 1:
            raise Blocked("Студия показывает несколько публичных адресов. Нужна ручная сверка")
        return next(iter(urls), "")

    def public_evidence(self, url: str, article: PreparedArticle) -> int | None:
        # Новая вкладка оставляет исходный черновик/диалог на месте для сверки.
        page = self.page.context.new_page()
        try:
            public = StudioUI(page, self.channel, self.rules)
            response = page.goto(public_url(url), wait_until="domcontentloaded", timeout=45000)
            public.guard()
            if response and response.status in (404, 410):
                return None
            if public_url(page.url) != public_url(url):
                raise Blocked("Публичная статья перенаправила на другой материал")
            title = public.one("public_title")
            if compact(title.inner_text()) != compact(article.title):
                raise Blocked("Публичная ссылка ведёт на другой заголовок")
            body = public.one("public_body")
            # Публичная вёрстка может включать H1, подписи и плеер. Сверяем
            # содержательные блоки последовательно, ссылки и две картинки.
            text = compact(body.inner_text())
            position = 0
            for block in article.blocks:
                if block.kind == "image" or (block.kind == "quote" and article.schema_version >= 2):
                    continue
                needle = compact(block.text)
                found = text.find(needle, position)
                if found < 0:
                    raise Blocked("Не все блоки доступны в публичной статье")
                position = found + len(needle)
            links = body.locator("a[href]").evaluate_all("nodes => nodes.map(n => n.href)")
            if any(url not in links for _, url in render(article).links):
                raise Blocked("В публичной статье отсутствуют согласованные ссылки")
            if (
                body.locator("img").evaluate_all(
                    "nodes => nodes.filter(i => i.complete && i.naturalWidth >= 300).length"
                )
                < 2
            ):
                raise Blocked("Публичные иллюстрации ещё не доступны")
            dates = page.locator('meta[property="article:published_time"]').evaluate_all(
                "nodes => nodes.map(n => n.content)"
            )
            dates += body.locator("time[datetime]").evaluate_all(
                "nodes => nodes.map(n => n.getAttribute('datetime'))"
            )
            for raw in page.locator('script[type="application/ld+json"]').all_text_contents():
                try:
                    metadata = json.loads(raw)
                except ValueError:
                    continue
                objects = metadata if isinstance(metadata, list) else [metadata]
                objects += [
                    item
                    for obj in objects
                    if isinstance(obj, dict)
                    for item in obj.get("@graph", [])
                ]
                for obj in objects:
                    if (
                        isinstance(obj, dict)
                        and obj.get("headline") == article.title
                        and isinstance(obj.get("datePublished"), str)
                    ):
                        dates.append(obj["datePublished"])
            for date in dates:
                try:
                    stamp = datetime.fromisoformat(date.replace("Z", "+00:00"))
                    if stamp.utcoffset() is not None:
                        return int(stamp.timestamp())
                except ValueError:
                    continue
            return None
        finally:
            page.close()
