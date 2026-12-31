"""HTML для штатной вставки, без скриптов, data-URL и внутренних форматов Дзена."""

import re
from dataclasses import dataclass
from html import escape

from ..publishing import PreparedArticle
from ..queue import Blocked


def compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


@dataclass(frozen=True)
class EditorDocument:
    html: str
    text: str
    signature: str
    headings: tuple[str, ...]
    items: tuple[str, ...]
    quotes: tuple[str, ...]
    links: tuple[tuple[str, str], ...]
    markers: tuple[str, ...]


def render(article: PreparedArticle) -> EditorDocument:
    html = [f"<p>{escape(article.description)}</p>"]
    text = [article.description]
    expected = [article.description]
    headings, items, quotes, links, markers = [], [], [], [], []
    references = []
    listing = False
    for block in article.blocks:
        if listing and block.kind != "list_item":
            html.append("</ul>")
            listing = False
        content = escape(block.text)
        if block.kind == "image":
            image = next(image for image in article.images if image.role == block.role)
            marker = f"DZENIMAGE_{image.role}_{image.sha256}"
            markers.append(marker)
            html.extend([f"<p>{marker}</p>", f"<p>{escape(image.alt)}</p>"])
            text.extend([marker, image.alt])
            expected.extend([f"[[DA_IMAGE_{len(markers)}]]", image.alt])
            continue
        if block.kind == "quote" and article.schema_version >= 2:
            references.append(block.url)
            continue
        if block.kind == "heading":
            html.append(f"<h2>{content}</h2>")
            headings.append(block.text)
        elif block.kind == "list_item":
            if not listing:
                html.append("<ul>")
                listing = True
            html.append(f"<li>{content}</li>")
            items.append(block.text)
        elif block.kind == "quote":
            html.append(
                f'<blockquote>{content}<br><a href="{escape(block.url, quote=True)}">'
                f"{escape(block.url)}</a></blockquote>"
            )
            quotes.append(block.text + block.url)
            links.append((block.url, block.url))
        elif block.kind == "cta":
            html.append(f'<p><a href="{escape(block.url, quote=True)}">{content}</a></p>')
            links.append((block.text, block.url))
        elif block.kind == "paragraph":
            html.append(f"<p>{content}</p>")
        else:
            raise Blocked("Неизвестный блок для редактора Студии")
        text.append(block.text)
        expected.append(block.text)
        if block.kind == "quote":
            text.append(block.url)
            expected.append(block.url)
    if listing:
        html.append("</ul>")
    if references:
        html.append("<h2>Источники</h2>")
        headings.append("Источники")
        text.append("Источники")
        expected.append("Источники")
        for url in references:
            html.append(f'<p><a href="{escape(url, quote=True)}">{escape(url)}</a></p>')
            text.append(url)
            expected.append(url)
            links.append((url, url))
    return EditorDocument(
        "".join(html),
        "\n\n".join(text),
        compact("".join(expected)),
        tuple(headings),
        tuple(items),
        tuple(quotes),
        tuple(links),
        tuple(markers),
    )


# Чтение только DOM. Обработчики редактора и внутреннее состояние React не изменяются.
SNAPSHOT = """root => {
  const images = Array.from(root.querySelectorAll('img')).filter(img =>
    !img.closest('button,[aria-hidden="true"]'));
  let text = '';
  const walk = node => {
    if (node.nodeType === Node.TEXT_NODE) { text += node.textContent; return; }
    if (node.nodeType !== Node.ELEMENT_NODE ||
        node.matches('button,script,style,[aria-hidden="true"]')) return;
    if (node.tagName === 'IMG') {
      text += '[[DA_IMAGE_' + (images.indexOf(node) + 1) + ']]'; return;
    }
    for (const child of node.childNodes) walk(child);
  };
  walk(root);
  const contents = selector => Array.from(root.querySelectorAll(selector), el => el.textContent);
  return {
    text, headings: contents('h2,h3'), items: contents('li'), quotes: contents('blockquote'),
    links: Array.from(root.querySelectorAll('a[href]'), a => [a.textContent, a.getAttribute('href')]),
    images: images.map(img => ({src: img.currentSrc || img.src,
      ready: img.complete && img.naturalWidth >= 300 && img.naturalHeight > 0}))
  };
}"""


def verify_snapshot(observed: dict, expected: EditorDocument) -> list[str]:
    if compact(observed["text"]) != expected.signature:
        raise Blocked("Текст или порядок картинок в сохранённой статье изменился")
    for field in ("headings", "items", "quotes"):
        if tuple(map(compact, observed[field])) != tuple(map(compact, getattr(expected, field))):
            raise Blocked("Редактор изменил заголовки, списки или цитаты")
    if [(compact(text), url) for text, url in observed["links"]] != [
        (compact(text), url) for text, url in expected.links
    ]:
        raise Blocked("Редактор изменил текст ссылок или адреса с UTM")
    images = observed["images"]
    if len(images) != 2 or any(
        not image["ready"] or not image["src"].startswith("https://") for image in images
    ):
        raise Blocked("Ожидаются две полностью загруженные картинки, сохранённые площадкой")
    if images[0]["src"] == images[1]["src"]:
        raise Blocked("Вместо разных иллюстраций сохранён один файл")
    return [image["src"] for image in images]
