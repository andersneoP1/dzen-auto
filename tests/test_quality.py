import json
from sqlite3 import Connection

import pytest

from dzen.demo import SampleWriter, seed
from dzen.editorial import article
from dzen.providers import Reply
from dzen.quality import assess, process, verified
from dzen.queue import Blocked
from dzen.samples import SAMPLES


def test_full_checks(db: Connection) -> None:
    seed(db)
    for i in range(3):
        aid = process(db, SampleWriter(), str(i), demo=True)
        assert verified(db, aid)["revisions"] == 0
    with db:
        db.execute("UPDATE articles SET draft='{}' WHERE id=1")
    with pytest.raises(Blocked):
        verified(db, 1)
    with db:
        db.execute("UPDATE sources SET body='изменено'")
    with pytest.raises(Blocked):
        verified(db, 2)


def test_bounded(db: Connection) -> None:
    seed(db)

    class Bad(SampleWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            if task == "review":
                return Reply(
                    '{"approved":true,"issues":[],"unsupported":["неверно"]}', "review", "bad"
                )
            return super().ask(task, prompt, exclude=exclude)

    with pytest.raises(Blocked):
        process(db, Bad(), "slot", demo=True)
    assert article(db, 1)["state"] == "rejected"
    assert db.execute("SELECT count(*) FROM checks").fetchone()[0] == 3
    with pytest.raises(Blocked):
        process(db, Bad(), "slot", demo=True)


@pytest.mark.parametrize(
    "case",
    ["fact", "missing", "quote", "cliche", "grammar", "repeat", "archive", "short", "declarative"],
)
def test_negative(db: Connection, case: str) -> None:
    seed(db)
    a = verified(db, process(db, SampleWriter(), "first", demo=True))
    d = json.loads(a["draft"])
    ref = SAMPLES[0]
    steps = d["sections"][0]["steps"]
    if case == "fact":
        steps[0] = "Проверьте, как выросла прибыль на 60 процентов."
    if case == "missing":
        d["evidence"] = []
    if case == "quote":
        d["evidence"][0]["quote"] = "Чужая выдуманная фраза без какого-либо подтверждения."
    if case == "cliche":
        steps[0] = "Сравните уникальные результаты в современном мире."
    if case == "grammar":
        steps[0] = "Посмотрите сдесь на эти ошибки."
    if case == "repeat":
        steps[1] = steps[0]
    if case == "short":
        d["sections"] = d["sections"][:2]
    if case == "declarative":
        steps[0] = "CRM автоматически исключает дублирование."
    assert assess(
        d,
        [{"url": ref.url, "body": ref.body}],
        json.loads(a["review"]),
        [d] if case == "archive" else [],
    )


def test_evidence_and_structural_numbers(db: Connection) -> None:
    from dzen.quality import evaluate

    seed(db)
    row = verified(db, process(db, SampleWriter(), "x", demo=True))
    draft = json.loads(row["draft"])
    draft["title"] = "4 шага для проверки формы на сайте и заявки в CRM"
    quote = "В форме CRM доступны 12 полей для заполнения."
    refs = [{"url": SAMPLES[0].url, "body": quote}]
    draft["evidence"][0]["quote"] = quote
    review = json.loads(row["review"])
    result = evaluate(draft, refs, review, [])
    assert result["approved"] and len(result["numbers"]) == 2
    assert {e["basis"] for e in result["numbers"]} == {"число разделов", SAMPLES[0].url}
    draft["title"] = "5 шагов для проверки формы на сайте"
    assert not evaluate(draft, refs, review, [])["approved"]
    draft["title"] = "Проверка формы на сайте перед запуском CRM"
    draft["sections"][0]["steps"][1] = "Передайте заявку за 12 минут в отдел продаж."
    assert any("числа" in e for e in assess(draft, refs, review, []))


@pytest.mark.parametrize(
    "bad",
    [
        "CRM хранит все входящие сообщения.",
        "Мы настроили это для сети салонов.",
        "Давайте разберёмся в этом вопросе.",
        "Как языковая модель, я рекомендую внедрить CRM.",
    ],
)
def test_empty_or_unverified_claims(db: Connection, bad: str) -> None:
    seed(db)
    row = verified(db, process(db, SampleWriter(), "x", demo=True))
    draft = json.loads(row["draft"])
    draft["sections"][0]["steps"][0] = bad
    assert assess(
        draft, [{"url": SAMPLES[0].url, "body": SAMPLES[0].body}], json.loads(row["review"]), []
    )


def test_detailed_report_and_changed_context(db: Connection) -> None:
    from dzen.quality import report

    seed(db)
    for i in range(3):
        process(db, SampleWriter(), str(i), demo=True)
    data = report(db, 2)
    assert data["text_verified"] and data["demo"]
    details = data["checks"][0]
    assert details["reviewer"] != details["author"]
    assert details["approved"] and details["metrics"]["words"] >= 170
    assert details["evidence"][0]["matched"] and details["archive"]["compared"] == 1
    assert "features_total" in details["humanizer"]
    with db:
        db.execute("UPDATE sources SET body='Изменён контекст. '||body")
    assert not report(db, 2)["text_verified"]


def test_history_is_not_limited_to_first_hundred(db: Connection) -> None:
    from dzen.quality import duplicates

    seed(db)
    first, other = [
        json.loads(verified(db, process(db, SampleWriter(), str(i), demo=True))["draft"])
        for i in range(2)
    ]
    result = duplicates(first, [other] * 100 + [first | {"id": 99}], False)
    assert result["compared"] == 101 and result["nearest"]["id"] == 99
    assert result["duplicate"]


@pytest.mark.parametrize(
    "text,valid",
    [
        ("Допустим, 12 записей по 3 минуты — это 36 минут.", True),
        (
            "Допустим, 2 первичные записи по 5 минут и 3 переноса по 40 секунд — это 12 минут активной работы.",
            True,
        ),
        (
            "В условном примере 5 переносов записей по 1,5 минуты + 1 звонок по 30 секунд = 8 минут.",
            True,
        ),
        ("Допустим, 4 возврата по 2 минуты и 2 звонка по 3 минуты — это 6 минут.", False),
        ("Допустим, 4 записи по 2 минуты и 1 звонок по 2 часа — это 10 минут.", False),
        ("Допустим, 4 записи по 2 минуты и 1 звонок по 0 секунд = 8 минут.", False),
        ("Допустим, 1 час + 2 минуты и 2 звонка по 3 минуты = 68 минут.", False),
        ("Допустим, 4 записи по 2 минуты и 2 звонка по 3 минуты = 14 минут экономии.", False),
        ("В условном примере 24 звонка × 2,5 минуты = 1 час.", True),
        ("Для примера возьмём 2 часа − 30 минут = 90 минут.", True),
        ("Условный расчёт. 1 час + 30 секунд = 60,5 минуты.", True),
        ("В салонах 12 записей по 3 минуты — это 36 минут.", False),
        ("Допустим, 12 записей по 3 минуты — это 37 минут.", False),
        ("Допустим, 12 записей по 3 минуты — это 36 часов.", False),
        ("Допустим, 12,5 записей по 2 минуты — это 25 минут.", False),
        ("Допустим, 12 записей + 3 минуты = 15 минут.", False),
        ("Допустим, 12 минут × 3 минуты = 36 минут.", False),
        ("Допустим, 12 записей по 3 минуты — это 36 минут. Экономия 50%.", False),
        ("Допустим, 12 записей по 3 минуты — это 36 минут в любом салоне.", False),
    ],
)
def test_conditional_math(text: str, valid: bool) -> None:
    from dzen.quality import numbers

    draft = dict(
        title="Заявки", description="", cta="", sections=[dict(heading="Пример", steps=[text])]
    )
    data = numbers(draft, {})
    assert data and all(bool(n["basis"]) == valid for n in data)


def test_example_still_needs_review(db: Connection) -> None:
    from dzen.quality import evaluate

    seed(db)
    row = verified(db, process(db, SampleWriter(), "x", demo=True))
    draft = json.loads(row["draft"])
    refs = [{"url": SAMPLES[0].url, "body": SAMPLES[0].body}]
    draft["sections"][0]["steps"].append("Допустим, 6 проверок по 2 минуты — это 12 минут.")
    assert not evaluate(draft, refs, None, [])["approved"]
    assert evaluate(draft, refs, json.loads(row["review"]), [])["approved"]


def test_product_number_requires_its_documentation() -> None:
    from dzen.quality import CLAIM, numbers

    draft = dict(title="Проверьте Битрикс24 за 24 минуты", description="", cta="", sections=[])
    brand, promise = numbers(draft, {"Выдержка": "https://helpdesk.bitrix24.ru/open/27516124/"})
    assert brand["basis"] and promise["basis"] is None
    assert not any(n["basis"] for n in numbers(draft, {"Выдержка": "https://example.org/"}))
    assert not CLAIM.search("Закончите проверку.")
    assert CLAIM.search("Этого требует закон.")
