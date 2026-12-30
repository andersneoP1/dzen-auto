"""Проверки транспортной границы. Цена чужого тарифного плана приложению неизвестна."""

from decimal import Decimal, InvalidOperation
from typing import Any

from ..config import Settings
from ..privacy import PRIVATE


def contains_key(cfg: Settings, text: str) -> bool:
    """Не допускаем перенос настроенных ключей в текст или метаданные модели."""
    return any(len(value) >= 8 and value in text for value in cfg.keys.values())


def request_matches(
    cfg: Settings, name: str, headers: dict[str, str], body: dict[str, Any]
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
            if body["messages"] != [{"role": "user", "content": text}]:
                return False
            if name == "ollama" and (
                body["stream"] is not False
                or body["think"] is not False
                or body["options"] != {"num_ctx": 4096, "num_predict": 350}
            ):
                return False
    except (TypeError, KeyError, IndexError):
        return False
    return (
        isinstance(text, str)
        and 1 <= len(text) <= (2048 if name == "cloudflare" else 24000)
        and not PRIVATE.search(text)
        and not contains_key(cfg, text)
    )


def cost_alarm(reply: dict) -> bool:
    """Отсутствующее поле не подтверждает стоимость. Сигнал ненулевой цены останавливает сеть."""
    for source in (reply, reply.get("usage"), reply.get("usageMetadata")):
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
