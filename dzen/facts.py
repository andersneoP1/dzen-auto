"""Основания для чисел и разбор предложений до независимой рецензии."""

import re
from decimal import Decimal

from .semantics import morph

CLAIM = re.compile(
    r"[%₽$@<>]|https?://|\b(гарант\w*|окуп\w*|всегда|никогда|обязан\w*|доказан\w*|статистик\w*|закон(?!ч)\w*|удво\w*|увелич\w*|ускоря\w*|сокраща\w*|уменьша\w*|улучш\w*|исключает|обеспечива\w*|снижает|повышает|наш\w*|отзыв\w*|кейс\w*|миллион\w*|рубл\w*|выручк\w*|прибыл\w*|экономит|лучший|бесплатн\w*|процент\w*|обеща\w*|добил\w*|добились|вырос\w*|сэконом\w*|автоматически|позволяет|поддерживает|гарантированно|встроенн\w*)\b",
    re.I,
)


def prose(draft: dict) -> list[str]:
    return [draft["description"], draft["cta"]] + [
        s for sec in draft["sections"] for s in (sec["heading"], *sec["steps"])
    ]


_VALUE = r"(?:0|[1-9][0-9]{0,5})(?:[.,][0-9]{1,3})?"
_MONEY = rf"(?:{_VALUE}|[1-9][0-9]{{0,2}}[ \u00a0\u202f][0-9]{{3}}(?:[.,][0-9]{{1,2}})?)"
_TIME = r"секунд(?:а|ы|у)?|минут(?:а|ы|у)?|час(?:а|ов)?"
_ITEM = (
    r"(?:первичн(?:ая|ые|ых)\s+)?запис(?:ь|и|ей)|заяв(?:ка|ки|ок|ку)|"
    r"перенос(?:а|ов)?(?:\s+записей)?|диалог(?:а|ов)?|звон(?:ок|ка|ков)|"
    r"обращени(?:е|я|й)|заказ(?:а|ов)?|провер(?:ка|ки|ок|ку)|повтор(?:а|ов)?|возврат(?:а|ов)?"
)
_LABOUR = re.compile(
    rf"(?:условный расч[её]т[.:]|допустим,|в условном примере)\s+"
    rf"(?P<time>{_VALUE})\s+(?P<unit>{_TIME})\s+(?:×|х|x|\*|(?:оплачива(?:ется|ются)\s+)?по)\s+"
    rf"(?P<rate>{_MONEY})\s+(?:рубл(?:ь|я|ей)|₽)\s*(?:в час|/ч)"
    rf"(?::\s*(?P=time)\s*[×хx*]\s*(?P=rate)\s*/\s*(?P<divisor>1|60|3600))?"
    rf"\s+(?:=|— это|—)\s+(?P<cost>{_MONEY})\s+(?:рубл(?:ь|я|ей)|₽)[.]?",
    re.I,
)
_EXAMPLE = re.compile(
    rf"(?:условный расч[её]т[.:]|допустим,|для примера возьм[её]м|в условном примере)\s+"
    rf"(?P<a>{_VALUE})\s+(?P<left>{_ITEM}|{_TIME})"
    rf"(?P<period>\s+(?:в|за)\s+(?:смену|день|неделю|месяц|год))?\s+"
    rf"(?P<op>×|х|x|\*|по|\+|−|-)\s+(?P<b>{_VALUE})\s+(?P<right>{_TIME})"
    rf"(?:\s+(?:и|\+)\s+(?P<extra>[1-9][0-9]{{0,5}})\s+(?:{_ITEM})"
    rf"\s+(?:по|×|х|x|\*)\s+(?P<duration>{_VALUE})\s+(?P<extra_unit>{_TIME}))?"
    rf"\s+(?:=|— это|—)\s+(?P<c>{_VALUE})\s+(?P<unit>{_TIME})(?:\s+активной работы)?[.]?",
    re.I,
)


def seconds(value: str, unit: str) -> Decimal:
    multiplier = 3600 if unit.startswith("час") else 60 if unit.startswith("мин") else 1
    return Decimal(value.replace(",", ".")) * multiplier


def example_basis(part: str) -> str | None:
    """Лишь целый абзац с отмеченными допущениями, единицами и точным итогом."""
    text = part.strip().lower()
    if amount := _LABOUR.fullmatch(text):
        duration = seconds(amount["time"], amount["unit"])
        rate = Decimal("".join(amount["rate"].split()).replace(",", "."))
        cost = Decimal("".join(amount["cost"].split()).replace(",", "."))
        if amount["divisor"] and seconds("1", amount["unit"]) * int(amount["divisor"]) != 3600:
            return None
        if rate and duration and cost * 3600 == duration * rate:
            return "условная стоимость труда, время и часовая ставка проверены арифметически"
        return None

    m = _EXAMPLE.fullmatch(text)
    if not m:
        return None
    a = Decimal(m["a"].replace(",", "."))
    b = seconds(m["b"], m["right"])
    result = seconds(m["c"], m["unit"])
    if not a or not b:
        return None
    if m["op"] in ("+", "-", "−"):
        if m["extra"] or m["period"] or not re.fullmatch(_TIME, m["left"]):
            return None
        first = seconds(m["a"], m["left"])
        expected = first + b if m["op"] == "+" else first - b
    else:
        if not re.fullmatch(_ITEM, m["left"]) or not m["a"].isdecimal():
            return None
        expected = a * b
        if m["extra"]:
            duration = seconds(m["duration"], m["extra_unit"])
            if not duration:
                return None
            expected += Decimal(m["extra"]) * duration
    return "условный расчёт, арифметика и единицы проверены" if result == expected else None


def arithmetic(draft: dict) -> list[dict]:
    """Диагностика первых формул не обосновывает остальные фразы абзаца."""
    findings = []
    duration = None
    paragraphs = (p for section in draft["sections"] for p in section["steps"])
    for index, part in enumerate(paragraphs, 1):
        expression = part.strip()
        if not example_basis(expression):
            expression = re.split(r"(?<=\.)\s+(?=[А-ЯЁ])", expression, maxsplit=1)[0]
            if not example_basis(expression):
                continue
        text = expression.lower()
        linked = None
        if step := _EXAMPLE.fullmatch(text):
            duration = seconds(step["c"], step["unit"])
        elif amount := _LABOUR.fullmatch(text):
            linked = seconds(amount["time"], amount["unit"]) == duration
        findings.append(
            dict(
                paragraph=index,
                expression=expression,
                standalone=expression == part.strip(),
                linked=linked,
            )
        )
    return findings


def labour_errors(draft: dict, topic: str) -> list[str]:
    """В смете ручного труда сумма времени должна перейти в расчёт затрат без подмены."""
    if not re.search(r"сколько.*стоит.*(?:ручн|рабочее время|труд)", topic, re.I):
        return []
    duration = None
    linked = False
    for section in draft["sections"]:
        for part in section["steps"]:
            if not example_basis(part):
                continue
            text = part.strip().lower()
            if step := _EXAMPLE.fullmatch(text):
                duration = seconds(step["c"], step["unit"])
            if amount := _LABOUR.fullmatch(text):
                if seconds(amount["time"], amount["unit"]) != duration:
                    return ["В расчёт стоимости перенесите итоговое время из предыдущего примера"]
                linked = True
    if not linked:
        return [
            "Сначала посчитайте время операций, затем его стоимость по часовой ставке. Каждый условный расчёт отдельным абзацем."
        ]
    return []


def statements(parts: list[str], quotes: dict[str, str]) -> list[str]:
    """Отмечаем самостоятельное сообщение о результате, даже без чисел."""
    found = []
    for part in parts:
        if example_basis(part):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", part):
            if sentence in quotes or sentence.endswith("?"):
                continue
            words = re.findall(r"[а-яё]+", sentence.lower())
            if not words or words[0] in ("если", "когда", "пока", "чтобы"):
                continue
            for word in words:
                parses = morph().parse(word)
                if any("impr" in p.tag for p in parses) or "INFN" in parses[0].tag:
                    break
                if "indc" in parses[0].tag:
                    found.append(sentence)
                    break
    return found


# Эти сигналы нельзя снять отнесением фразы к авторским рассуждениям.
FACT = re.compile(
    r"\b(?:я|мы|мне|мои|мо[её]м|моих|моей|моя|мой|у нас|в моей практике|"
    r"по данным|по опыту|в среднем|большинство|каждый второй|все компании|"
    r"сэконом\w*|добил\w*|внедрили|настроили|потеряли|получили|"
    r"вырос\w*|упал\w*|снизил\w*|увеличил\w*|сократил\w*)\b",
    re.I,
)
PRODUCT = re.compile(
    r"\b(?:crm|срм|битрикс24|сервис\w*|программ[аеыу]|систем[аеыу]|приложени[ея]|"
    r"платформ[аеыу]|алгоритм\w*|бот|модуль|power automate|google calendar)\b",
    re.I,
)


def scrutiny(draft: dict) -> list[str]:
    """Нумерация одинакова в запросе и при проверке ответа, включая заголовок."""
    quotes = {e["quote"]: e["url"] for e in draft["evidence"]}
    return statements([draft["title"], *prose(draft)], quotes)


def requires_evidence(sentence: str) -> bool:
    return bool(FACT.search(sentence) or CLAIM.search(sentence) or PRODUCT.search(sentence))
