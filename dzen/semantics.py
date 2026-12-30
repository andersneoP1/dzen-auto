"""Сопоставление русских текстов без внешних API и фоновой загрузки моделей."""

import math
import re
from functools import lru_cache
from typing import Any

from pymorphy3 import MorphAnalyzer
from rapidfuzz import fuzz

from .config import ROOT
from .queue import Blocked

STOP = set(
    "как и где куда зачем что почему кто в по свой на мы при это с из или к по для о не ли за у ваш".split()
)
# Понятия предметной области. Синонимы сводятся к общему признаку после лемматизации.
GROUPS = (
    "crm срм црм",
    "заявка обращение лид лида",
    "покупатель клиент заказчик",
    "проверка проверить сверить сверка проконтролировать контроль",
    "пропасть потерять исчезнуть пропадать терять теряться потеряться потеря пропажа исчезновение",
    "дубль дубликат дублирование задвоение повтор повторный повторить повторяться дублировать",
    "сбой ошибка неполадка неисправность",
    "перенос перенести передача передать отправка отправить пересылка переслать",
    "визит прием приём посещение встреча",
    "запись бронирование бронь забронировать записаться",
    "отменить отмена аннулировать аннулирование",
    "оплата платёж платеж оплатить",
    "настройка настроить наладить",
    "вебхук webhook",
    "уведомление оповещение напоминание",
    "сотрудник специалист работник",
    "сайт вебсайт страница",
)
ALIASES = {word: group.split()[0] for group in GROUPS for word in group.split()}


@lru_cache(maxsize=1)
def morph() -> MorphAnalyzer:
    return MorphAnalyzer()


@lru_cache(maxsize=20000)
def lemma(word: str) -> str:
    return morph().parse(word)[0].normal_form


@lru_cache(maxsize=4096)
def signature(text: str) -> str:
    return " ".join(
        sorted(
            {
                lemma(w)
                for w in re.findall("[а-яa-z0-9]+", text.lower().replace("ё", "е"))
                if len(w) > 1 and w not in STOP
            }
        )
    )


@lru_cache(maxsize=4096)
def concepts(text: str) -> frozenset[str]:
    return frozenset(ALIASES.get(w, w) for w in signature(text).split())


def overlap(left: str, right: str) -> float:
    a, b = concepts(left), concepts(right)
    if len(a & b) < 3:
        return 0.0
    return len(a & b) / math.sqrt(len(a) * len(b))


@lru_cache(maxsize=1)
def _encoder() -> tuple[Any, Any]:
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError:
        raise Blocked("Установите requirements-semantic.txt") from None
    folder = ROOT / "local" / "minilm"
    tokenizer = folder / "tokenizer.json"
    weights = folder / "model_quint8_avx2.onnx"
    if not tokenizer.is_file() or not weights.is_file():
        raise Blocked("Для DA_SEMANTIC=1 выполните python scripts/semantic_model.py")
    tok = Tokenizer.from_file(str(tokenizer))
    tok.enable_truncation(max_length=128)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(weights), options, providers=["CPUExecutionProvider"])
    return tok, session


@lru_cache(maxsize=4096)
def vector(text: str) -> tuple[float, ...]:
    """Среднее по токенам без заполнения, L2-нормировка для косинусного сходства."""
    tok, session = _encoder()
    import numpy as np

    tokens = tok.encode(text)
    values = {
        "input_ids": tokens.ids,
        "attention_mask": tokens.attention_mask,
        "token_type_ids": tokens.type_ids,
    }
    inputs = {i.name: np.array([values[i.name]], dtype=np.int64) for i in session.get_inputs()}
    output = session.run(None, inputs)[0][0]
    pooled = np.average(output, axis=0, weights=tokens.attention_mask)
    length = np.linalg.norm(pooled)
    if not np.isfinite(length) or length <= 0 or pooled.shape != (384,):
        raise Blocked("Неверный формат локальной модели")
    return tuple((pooled / length).tolist())


def similarity(left: str, right: str, *, semantic: bool = False) -> float:
    score = overlap(left, right)
    if semantic:
        score = max(score, math.sumprod(vector(left), vector(right)))
    return round(min(1.0, score), 4)


def same_topic(left: str, right: str, *, semantic: bool = False) -> bool:
    a, b = signature(left), signature(right)
    return a == b or fuzz.ratio(a, b) >= 86 or similarity(left, right, semantic=semantic) >= 0.87
