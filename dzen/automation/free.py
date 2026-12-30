"""Проверки транспортной границы. Цена чужого тарифного плана приложению неизвестна."""

import base64
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any

from PIL import Image

from ..config import Settings
from ..privacy import PRIVATE

MAX_PROMPT = 24_000


def contains_key(cfg: Settings, text: str) -> bool:
    """Не допускаем перенос настроенных ключей в текст или метаданные модели."""
    return any(len(value) >= 8 and value in text for value in cfg.keys.values())


def single_image(images: Any) -> bool:
    if (
        not isinstance(images, list)
        or len(images) != 1
        or not isinstance(images[0], str)
        or len(images[0]) > 21_333_336
    ):
        return False
    try:
        data = base64.b64decode(images[0], validate=True)
        if not 1 <= len(data) <= 16_000_000:
            return False
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as img:
            if img.width * img.height > 20_000_000 or getattr(img, "is_animated", False):
                return False
            img.verify()
    except (ValueError, SyntaxError, OSError, Image.DecompressionBombError):
        return False
    return True


def request_matches(
    cfg: Settings, name: str, task: str, headers: dict[str, str], body: dict[str, Any]
) -> bool:
    """Заголовок относится к разрешённому аккаунту. В запросе только один текстовый ввод."""
    expected = {}
    if name != "ollama":
        key = cfg.keys.get(name, "")
        if not key.strip():
            return False
        expected = (
            {"x-goog-api-key": key} if name == "gemini" else {"Authorization": "Bearer " + key}
        )
    if headers != expected:
        return False
    try:
        if name == "cloudflare":
            text = body["prompt"]
        elif name == "gemini":
            text = body["contents"][0]["parts"][0]["text"]
            if body["contents"] != [{"parts": [{"text": text}]}]:
                return False
        else:
            text = body["messages"][0]["content"]
            message = {"role": "user", "content": text}
            if name == "ollama" and task == "inspect":
                images = body["messages"][0]["images"]
                if not single_image(images) or not isinstance(text, str) or len(text) > 4000:
                    return False
                message["images"] = images
            if body["messages"] != [message]:
                return False
            if name == "ollama" and (
                body["stream"] is not False
                or body["think"] is not False
                or body["options"] != {"num_ctx": 4096, "num_predict": 350}
            ):
                return False
    except (TypeError, KeyError, IndexError, ValueError):
        return False
    return (
        isinstance(text, str)
        and 1 <= len(text) <= (2048 if name == "cloudflare" else MAX_PROMPT)
        and not PRIVATE.search(text)
        and not contains_key(cfg, text)
    )


def cost_alarm(reply: dict) -> bool:
    """Отсутствующее поле не подтверждает стоимость. Сигнал ненулевой цены останавливает сеть."""
    for source in (reply, reply.get("usage"), reply.get("usageMetadata"), reply.get("error")):
        if not isinstance(source, dict):
            continue
        for key in ("cost", "total_cost", "totalCost"):
            if key not in source or source[key] is None:
                continue
            try:
                if not Decimal(str(source[key])).is_zero():
                    return True
            except InvalidOperation:
                return True
    return False
