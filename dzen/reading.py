"""Наблюдаемые особенности русской прозы. Никаких переписываний и оценок авторства."""

import re
from collections import Counter
from functools import lru_cache
from statistics import mean, pstdev

from .semantics import morph

WORDS = re.compile(r"[а-яёa-z0-9]+", re.I)
ORDERS = re.compile(r"\b(?:проверьте|сверьте|попросите)\b", re.I)
MONEY = re.compile(
    r"\b(?:затрат|ден[ье]|стоимост|цен[аыеу]|рубл|расход|ставк|оплат|марж|бюджет)\w*|₽", re.I
)
CONSEQUENCES = re.compile(
    r"\b(?:час|врем|минут|просто[йя]|потер|риск|очеред|срок|ожидани|опозд|ущерб|задерж|ошиб|передел)\w*",
    re.I,
)


def reading_parts(draft: dict) -> list[str]:
    return [
        draft["title"],
        draft["description"],
        *(part for s in draft["sections"] for part in (s["heading"], *s["steps"])),
        draft["cta"],
    ]


def opening(text: str) -> str:
    return " ".join(WORDS.findall(text.casefold())[:3])


@lru_cache(maxsize=16384)
def imperative(word: str) -> bool:
    # Только формы обращения на «вы». В неоднозначных случаях это оценка.
    return word.endswith(("те", "тесь")) and any(
        "impr" in p.tag and "plur" in p.tag for p in morph().parse(word)
    )


def profile(draft: dict) -> dict:
    paragraphs = [p for sec in draft["sections"] for p in sec["steps"]]
    sentences = [
        words
        for p in paragraphs
        for s in re.split(r"(?<=[.!?…])\s+", p)
        if (words := WORDS.findall(s.lower()))
    ]
    commands = Counter(w for words in sentences for w in words if imperative(w))
    lengths = [len(words) for words in sentences]
    text = "\n\n".join(reading_parts(draft))
    body = "\n".join(paragraphs)
    lead = paragraphs[0]
    return {
        "characters": len(text),
        "shape": [len(s["steps"]) for s in draft["sections"]],
        "intro": opening(draft["description"]),
        "lead": opening(lead),
        "cta_start": opening(draft["cta"]),
        "questions": sum(s["heading"].endswith("?") for s in draft["sections"]),
        "sentences": len(sentences),
        "sentence_mean": round(mean(lengths), 1) if lengths else 0,
        "sentence_sd": round(pstdev(lengths), 1) if lengths else 0,
        "paragraph_sd": round(pstdev(len(p.split()) for p in paragraphs), 1),
        "imperatives": commands.total(),
        "orders": len(ORDERS.findall(body)),
        "commands_per_100": round(100 * commands.total() / max(1, sum(lengths)), 2),
        "command_starts": sum(imperative(words[0]) for words in sentences),
        "money_paragraphs": sum(bool(MONEY.search(p)) for p in paragraphs),
        "consequence_paragraphs": sum(bool(CONSEQUENCES.search(p)) for p in paragraphs),
    }


def recent_pattern(draft: dict) -> dict:
    """Для модели только структурные признаки, без фрагментов чужих статей."""
    lead = draft["sections"][0]["steps"][0]
    return {
        "paragraphs_by_section": [len(s["steps"]) for s in draft["sections"]],
        "question_headings": sum(s["heading"].endswith("?") for s in draft["sections"]),
        "question_title": "?" in draft["title"],
        "lead_question": "?" in lead,
        "lead_conditional": bool(re.match("если|представ|допустим", lead, re.I)),
        "cta_question": "?" in draft["cta"],
    }


def style_notes(
    draft: dict, history: list[dict], metrics: dict, soft: dict
) -> tuple[list[str], list[str]]:
    """Ошибки требуют доработки. Подсказки предназначены для следующей редакции."""
    errors: list[str] = []
    hints: list[str] = []
    recent = history[:3]
    pattern = recent_pattern(draft)
    if len(recent) == 3 and all(len(old["sections"]) == len(draft["sections"]) for old in recent):
        errors.append("Четвёртый раз подряд столько же разделов. Измените ход рассуждения.")
    elif len(recent) >= 2 and all(recent_pattern(old) == pattern for old in recent[:2]):
        errors.append("Повтор композиции двух предыдущих материалов. Смените порядок и ритм.")
    for key, fragment, field in (
        ("intro", "лида", "description"),
        ("lead", "первого абзаца", None),
        ("cta_start", "приглашения", "cta"),
    ):
        start = metrics[key]
        if len(start.split()) == 3 and any(
            opening(old[field] if field else old["sections"][0]["steps"][0]) == start
            for old in recent
        ):
            errors.append(f"Повтор начала {fragment} в соседних материалах.")
    if len(metrics["shape"]) >= 4 and max(metrics["shape"]) == 1 and metrics["characters"] < 2200:
        errors.append(
            "Получился конспект. Раскройте главный довод и альтернативу, объедините разрозненные тезисы."
        )
    if metrics["orders"] >= 6 or (
        metrics["sentences"] >= 18 and metrics["command_starts"] * 3 > metrics["sentences"]
    ):
        errors.append("Слишком много команд. Покажите цену решения и ход мысли владельца.")
    if not (metrics["money_paragraphs"] or metrics["consequence_paragraphs"]):
        hints.append("Поясните, чем владелец рискует и как это заметить в работе.")
    if metrics["characters"] < 4000:
        hints.append(
            f"Сейчас {metrics['characters']} знаков и {sum(metrics['shape'])} абзацев. Если довод неполон, покажите выбор, контрпример и цену ошибки. Цель 4000–7000 знаков без повторов."
        )
    if metrics["sentence_sd"] < 3 or metrics["paragraph_sd"] < 3:
        hints.append("Ровный ритм. Выделите переломную мысль и свяжите соседние доводы.")
    return errors, hints + humanizer_notes(soft)


def humanizer_notes(soft: dict) -> list[str]:
    hints = []
    for finding in soft["findings"][:4]:
        example = next((s["fragment"] for s in finding["samples"] if s.get("fragment")), "")
        hints.append(f"Humanizer RU · {finding['pattern']} · {example[:90]}")
    return hints
