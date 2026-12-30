"""Проверка комплекта до запуска браузера и контракт сохранённого макета."""

from datetime import datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote

from PIL import Image

from ..automation.adapters import materials
from ..config import SERVICES, Settings, service_url
from ..privacy import PRIVATE
from ..publishing import Block, PreparedArticle, utm
from ..queue import MOSCOW, Blocked
from ..visuals import LICENSES


def schedule_text(when: datetime | None, now: int, *, reopening: bool = False) -> str:
    """Только имитация настройки «Опубликовать позже». Очередь имеет собственный срок."""
    if when is None:
        return ""
    # Повторное чтение уже сохранённого макета допустимо и после указанной даты.
    # При этом сверка JSON и HTML по-прежнему требует точного совпадения времени.
    if when.utcoffset() is None or (
        not reopening and not 3600 <= when.timestamp() - now <= 365 * 86400
    ):
        raise Blocked("Для макета задайте время с часовым поясом от часа до 365 дней вперёд")
    return when.astimezone(MOSCOW).isoformat(timespec="seconds")[:19]


def validate(article: PreparedArticle, root: Path) -> dict[str, bytes]:
    """Проверяем также входы адаптера вне очереди, без обращений по ссылкам."""
    slug = SERVICES.get(article.category)
    key = f"{'demo-' if article.demo else ''}{slug}-{article.article_id}"
    kinds = [b.kind for b in article.blocks]
    if (
        not slug
        or article.key != key
        or article.article_id <= 0
        or article.schema_version not in (1, 2)
        or not article.title.strip()
        or "www." in article.title.casefold()
        or not article.description.strip()
        or any(
            PRIVATE.search(value)
            for value in (
                article.title,
                article.description,
                *(i.alt for i in article.images),
                *(b.text for b in article.blocks),
            )
        )
        or kinds.count("cta") != 1
        or kinds[-1] != "cta"
        or not {"heading", "quote"} <= set(kinds)
        or not {"paragraph", "list_item"}.intersection(kinds)
        or kinds[0] != "image"
        or any(
            (b.kind == "image" and b.text) or (b.kind != "image" and b.role) for b in article.blocks
        )
        or any(b.kind != "image" and not b.text.strip() for b in article.blocks)
    ):
        raise Blocked("Проверьте текст, источники и идентификатор комплекта")
    for block in article.blocks:
        if block.kind in ("cta", "quote"):
            url = service_url(Settings(root, contact_url=block.url), article.category)
            if PRIVATE.search(unquote(url)) or (
                block.kind == "cta" and url != utm(url, slug, article.key)
            ):
                raise Blocked("Сверьте адрес, параметры UTM и версию ссылки")
        elif block.url or block.kind not in ("heading", "paragraph", "list_item", "image"):
            raise Blocked("Неизвестный тип блока или лишняя ссылка")
    media = root.resolve() / "media"
    if media.resolve() != media or len({i.sha256 for i in article.images}) != 2:
        raise Blocked("Нужны два разных файла в каталоге media")
    for image in article.images:
        path = Path(image.path)
        if (
            path.parent != Path("media")
            or path.drive
            or (root / path).is_symlink()
            or image.origin not in LICENSES
            or LICENSES[image.origin] != image.license
            or (image.origin == "sample") != article.demo
            or not image.alt.strip()
        ):
            raise Blocked("Проверьте путь, подпись, происхождение и права на иллюстрацию")
    data = materials(article, root)
    for image in article.images:
        try:
            with Image.open(BytesIO(data[image.role + ".webp"]), formats=["WEBP"]) as opened:
                if opened.size != (image.width, image.height):
                    raise Blocked("Размеры WebP отличаются от комплекта")
                opened.load()
        except (OSError, ValueError, Image.DecompressionBombError):
            raise Blocked("Не удалось прочитать WebP") from None
    return data


def fields(article: PreparedArticle, block: Block) -> dict[str, str]:
    if block.kind == "image":
        image = next(i for i in article.images if i.role == block.role)
        return {"kind": "image", "text": image.alt, "role": image.role, "sha256": image.sha256}
    result = {"kind": block.kind, "text": block.text}
    if block.url:
        result["url"] = block.url
    return result


def document(article: PreparedArticle, when: str) -> dict:
    """Точный порядок, подписи и ссылки для независимой сверки с выгрузкой Chromium."""
    return {
        "title": article.title,
        "description": article.description,
        "schema_version": article.schema_version,
        "scheduled_msk": when,
        "blocks": [fields(article, b) for b in article.blocks],
    }
