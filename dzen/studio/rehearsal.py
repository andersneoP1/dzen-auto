"""Playwright работает только с локальными файлами, в одноразовом контексте."""

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ..automation.adapters import reader
from ..publishing import PreparedArticle
from ..queue import Blocked
from .browser import chromium
from .document import document, fields

if TYPE_CHECKING:
    from playwright.sync_api import Page, Route

EDITOR = Path(__file__).with_name("editor.html")
FILES = ("draft.json", "cover.webp", "detail.webp")
MISMATCH = "Локальный черновик отличается от комплекта. Проверьте файлы и версию"


def enter(
    page: "Page", article: PreparedArticle, data: dict[str, bytes], when: str, folder: Path
) -> None:
    page.get_by_role("button", name="Создать черновик", exact=True).click()
    page.get_by_label("Заголовок", exact=True).fill(article.title)
    page.get_by_label("Анонс", exact=True).fill(article.description)
    if article.schema_version == 2:
        page.get_by_label("Выдержки отдельно").check()
    if when:
        page.get_by_label("Время макета по Москве").fill(when)
    for index, block in enumerate(article.blocks, 1):
        part = fields(article, block)
        page.get_by_role("combobox", name="Формат", exact=True).select_option(block.kind)
        page.get_by_label("Текст или подпись").fill(part["text"])
        if block.kind == "image":
            name = block.role + ".webp"
            page.get_by_role("combobox", name="Место изображения").select_option(block.role)
            page.get_by_label("Файл WebP").set_input_files(
                {"name": name, "mimeType": "image/webp", "buffer": data[name]}
            )
        elif block.url:
            page.get_by_label("Адрес ссылки").fill(block.url)
        page.get_by_role("button", name="Добавить блок").click()
        # Чтение WebP асинхронно. Следующий блок допустим только после вставки предыдущего.
        page.get_by_role("status").filter(has_text=re.compile(f"^Блоков {index}$")).wait_for()
    with page.expect_download() as downloaded:
        page.get_by_role("button", name="Сохранить локально").click()
    downloaded.value.save_as(folder / "draft.json")


def verify_files(folder: Path, article: PreparedArticle, data: dict[str, bytes], when: str) -> None:
    if (
        not folder.is_dir()
        or folder.is_symlink()
        or folder.is_junction()
        or {p.name for p in folder.iterdir()} != {*FILES, "preview.html"}
        or any(p.is_symlink() or not p.is_file() for p in folder.iterdir())
    ):
        raise Blocked(MISMATCH)
    # JSON.stringify в редакторе и это независимое представление должны совпасть побайтно.
    payload = json.dumps(
        document(article, when), ensure_ascii=False, separators=(",", ":")
    ).encode()
    for name, content in (data | {"draft.json": payload}).items():
        path = folder / name
        if path.stat().st_size != len(content) or path.read_bytes() != content:
            raise Blocked(MISMATCH)


def verify_view(page: "Page", article: PreparedArticle, *, preview: bool, when: str) -> None:
    """Сверяем отрисованные блоки по порядку, вместе с типами, анкорами и подписями."""
    expected = [["H1", article.title, ""], ["P", article.description, ""]]
    refs = []
    tags = {"heading": "H2", "paragraph": "P", "list_item": "LI", "cta": "P", "quote": "BLOCKQUOTE"}
    for block in article.blocks:
        if block.kind == "image":
            expected.append(["FIGURE", fields(article, block)["text"], block.role])
        elif block.kind == "quote" and article.schema_version == 2:
            refs.append(["BLOCKQUOTE", block.text, block.url])
        else:
            expected.append([tags[block.kind], block.text, block.url])
    for scope, wanted in (("article", expected), ("details", refs)):
        actual = page.locator(scope).evaluate_all(
            """roots => roots.flatMap(root => Array.from(
              root.querySelectorAll('h1,h2,p,li,blockquote,figure'), node => {
                const link = node.querySelector('a');
                const text = node.querySelector('span,figcaption') || node;
                const tag = node.tagName === 'LI' && node.parentElement.tagName !== 'UL'
                  ? 'INVALID' : node.tagName;
                return [tag, text.textContent, link?.getAttribute('href') || node.dataset.role || ''];
              }))"""
        )
        if actual != wanted:
            raise Blocked("Изменились текст, оформление, ссылки или позиции изображений")
    label = when.replace("T", " ") if preview else when
    if page.locator("time").all_text_contents() != ([] if preview and not label else [label]):
        raise Blocked("Время макета расходится с переданным временем")
    pictures = page.get_by_role("img")
    if preview and pictures.evaluate_all(
        'images => images.map(img => img.getAttribute("src"))'
    ) != [i.role + ".webp" for i in article.images]:
        raise Blocked("В просмотре перепутаны файлы обложки и иллюстрации")
    sizes = pictures.evaluate_all(
        """images => Promise.all(images.map(async img => {
          await img.decode();
          return [img.alt, img.naturalWidth, img.naturalHeight, img.clientWidth > 0];
        }))"""
    )
    if sizes != [[i.alt, i.width, i.height, True] for i in article.images]:
        raise Blocked("Иллюстрации не загрузились или отличаются от комплекта")


def check_links(page: "Page", article: PreparedArticle) -> None:
    # Реальный клик в локальном просмотре, без перехода и без накрутки внешних счётчиков.
    page.evaluate("""() => document.addEventListener('click', event => {
        const a = event.target.closest('a');
        if (a) {
            event.preventDefault();
            document.body.dataset.clicked = a.getAttribute('href');
        }
    }, true)""")
    if article.schema_version == 2:
        page.locator("summary").click()
    links = page.get_by_role("link").all()
    if len(links) != sum(bool(b.url) for b in article.blocks):
        raise Blocked("Не все ссылки доступны")
    for link in links:
        page.locator("body").evaluate("node => delete node.dataset.clicked")
        link.click()
        if page.locator("body").get_attribute("data-clicked") != link.get_attribute("href"):
            raise Blocked("Не удалось проверить нажатие ссылки")
    if article.schema_version == 2:
        page.locator("summary").click()


def inspect_layout(page: "Page", shots: Path | None) -> None:
    for width, height, name in ((1360, 960, "desktop"), (390, 844, "mobile")):
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("window.scrollTo(0, 0)")
        if page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
            raise Blocked("Содержимое не помещается на экране")
        if shots:
            shots.mkdir(parents=True, exist_ok=True)
            save_shot(page, shots / f"{name}.png", full=True)
            if name == "desktop":
                save_shot(page, shots / "opening.png", full=False)


def save_shot(page: "Page", path: Path, *, full: bool) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise Blocked("Проверьте путь для снимка")
    if not path.exists():
        data = page.screenshot(full_page=full)
        with path.open("xb") as file:
            file.write(data)


def rehearse(
    article: PreparedArticle,
    images: dict[str, bytes],
    when: str,
    folder: Path,
    *,
    create: bool,
    shots: Path | None = None,
) -> None:
    assets = images | {"preview.html": reader(article, mock=True, when=when)}
    if not create:
        # Не исполняем изменённый вручную HTML даже при повторной сверке.
        verify_files(folder, article, assets, when)
    allowed = {
        p.resolve().as_uri()
        for p in (EDITOR, EDITOR.with_suffix(".js"), *(folder / k for k in assets))
    }
    errors: list[str] = []

    def offline(route: "Route") -> None:
        if route.request.url in allowed:
            route.continue_()
        else:
            errors.append("Запрещён выход за пределы макета")
            route.abort()

    with chromium() as engine:
        browser = engine.launch(headless=True)
        try:
            context = browser.new_context(
                offline=True, service_workers="block", accept_downloads=True
            )
            context.route("**/*", offline)
            page = context.new_page()
            page.set_default_timeout(6000)
            page.on("pageerror", lambda _: errors.append("Ошибка локального редактора"))
            page.goto(EDITOR.as_uri())
            if create:
                enter(page, article, images, when, folder)
                for name, content in assets.items():
                    (folder / name).write_bytes(content)
                verify_files(folder, article, assets, when)
                page.reload()
            page.get_by_label("Открыть черновик").set_input_files([folder / k for k in FILES])
            page.get_by_role("status").filter(has_text="Открыт локальный черновик").wait_for()
            verify_view(page, article, preview=False, when=when)
            check_links(page, article)
            page.goto((folder / "preview.html").resolve().as_uri())
            page.reload()
            verify_view(page, article, preview=True, when=when)
            check_links(page, article)
            inspect_layout(page, shots)
            if errors:
                raise Blocked(errors[0])
        finally:
            browser.close()
