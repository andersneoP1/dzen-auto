"""Синтетические фразы и данные демо. Не результаты облачных моделей."""

import json
from sqlite3 import Connection

import pytest

from dzen.demo import SAMPLE_REVIEW, SampleWriter, seed
from dzen.editorial import article, ask_json, encode, prepare, recent_patterns, sources
from dzen.facts import arithmetic, example_basis, labour_errors, scrutiny
from dzen.providers import InvalidReply, Reply
from dzen.quality import evaluate, process
from dzen.reading import profile, style_notes
from tests.fixtures import FixtureWriter


@pytest.fixture
def example(db: Connection) -> tuple[dict, list[dict]]:
    seed(db)
    row = article(db, prepare(db, FixtureWriter(), "a", draft_only=True))
    return json.loads(row["draft"]), sources(db, row["topic_id"])


@pytest.mark.parametrize(
    ("line", "valid"),
    [
        ("Допустим, 45 минут × 600 рублей в час = 450 рублей.", True),
        ("Условный расчёт. 1,5 часа по 500 ₽/ч — это 750 ₽.", True),
        ("Допустим, 30 секунд × 600 рублей в час = 5 рублей.", True),
        ("Допустим, 45 минут × 600 рублей в час = 451 рубль.", False),
        ("В салонах 45 минут × 600 рублей в час = 450 рублей.", False),
        ("Допустим, 45 минут × 600 рублей в минуту = 450 рублей.", False),
        ("Допустим, 0 минут × 600 рублей в час = 0 рублей.", False),
        ("Допустим, 45 минут × 600 рублей в час = 450 рублей экономии.", False),
        ("Допустим, 45 минут × 600 рублей в час = 450 рублей. Это прибыль.", False),
        ("Допустим, 90 минут по 1 200 ₽/ч: 90 × 1 200 / 60 = 1 800 ₽.", True),
        ("Допустим, 90 минут по 1 200 ₽/ч: 90 × 1 200 / 30 = 1 800 ₽.", False),
        ("Допустим, 90 минут по 1 200 ₽/ч: 60 × 1 800 / 60 = 1 800 ₽.", False),
        ("Допустим, 90 минут по 1 200 ₽/ч = 18 00 ₽.", False),
        ("Допустим, 1 час в неделю + 30 минут — это 90 минут.", False),
    ],
)
def test_hourly_cost(line: str, valid: bool) -> None:
    assert bool(example_basis(line)) == valid


def test_cost_needs_matching_duration(example: tuple[dict, list[dict]]) -> None:
    draft, refs = example
    topic = "Сколько стоит ручная запись"
    paragraphs = draft["sections"][0]["steps"]
    paragraphs.append("Допустим, 6 записей по 5 минут — это 30 минут.")
    assert labour_errors(draft, topic)
    paragraphs.append("Допустим, 45 минут × 600 рублей в час = 450 рублей.")
    assert labour_errors(draft, topic)
    paragraphs[-1] = "Допустим, 0,5 часа × 600 рублей в час = 300 рублей."
    assert not labour_errors(draft, topic)
    result = evaluate(draft, refs, SAMPLE_REVIEW, [])
    assert result["approved"] and all(n["basis"] for n in result["numbers"])
    draft["cta"] = "Экономия 300 рублей в час."
    assert not evaluate(draft, refs, SAMPLE_REVIEW, [])["approved"]


def test_arithmetic_diagnostics_never_justify_neighbouring_text(
    example: tuple[dict, list[dict]],
) -> None:
    draft, refs = example
    topic = "Сколько стоит ручная работа"
    first = "Допустим, 9 звонков за смену по 10 минут — это 90 минут."
    second = "Допустим, 90 минут оплачиваются по 800 рублей в час: 90 × 800 / 60 = 1 200 рублей."
    steps = draft["sections"][0]["steps"]
    steps.extend([first + " Пояснение.", second + " Это подтверждает экономию 20 процентов."])
    findings = arithmetic(draft)
    assert len(findings) == 2 and findings[1]["linked"] is True
    assert not any(c["standalone"] for c in findings)
    assert labour_errors(draft, topic)
    local = evaluate(draft, refs, SAMPLE_REVIEW, [], topic=topic)
    assert not local["approved"] and any(n["basis"] is None for n in local["numbers"])
    steps[-2:] = [first, second]
    assert all(c["standalone"] for c in arithmetic(draft))
    assert not labour_errors(draft, topic)
    steps[-2] = "Допустим, 2 звонка по 10 минут — это 20 минут."
    assert arithmetic(draft)[-1]["linked"] is False
    assert labour_errors(draft, topic)


def test_short_section_and_independent_classification(example: tuple[dict, list[dict]]) -> None:
    draft, refs = example
    parts = draft["sections"]
    parts[1]["steps"].extend(parts[0]["steps"][1:])
    parts[0]["steps"] = parts[0]["steps"][:1]
    parts[1]["steps"].append("В условной ситуации решение зависит от цены промедления.")
    candidates = scrutiny(draft)
    assert candidates
    assert not evaluate(draft, refs, SAMPLE_REVIEW, [])["approved"]
    verdict = SAMPLE_REVIEW | {"judgments": list(range(1, len(candidates) + 1))}
    assert evaluate(draft, refs, verdict, [])["approved"]
    for claim in (
        "CRM хранит все входящие сообщения.",
        "Мы настроили это для сети салонов.",
        "Выручка выросла.",
        "Программа отправляет письма клиенту.",
    ):
        parts[1]["steps"][-1] = claim
        assert not evaluate(draft, refs, verdict, [])["approved"]
    parts[1]["steps"][-1] = draft["evidence"][0]["quote"]
    assert not evaluate(draft, refs, verdict, [])["approved"]


@pytest.mark.parametrize(
    "changes",
    [
        {"judgments": [True]},
        {"judgments": [99]},
        {"owner": {"decision": "нет"}},
        {"judgments": [1, 1]},
    ],
)
def test_cannot_invent_review_scope(example: tuple[dict, list[dict]], changes: dict) -> None:
    class BadReview:
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            return Reply(encode(SAMPLE_REVIEW | changes), "gemini", "mock-review")

    with pytest.raises(InvalidReply):
        ask_json(BadReview(), "review", {"article": example[0]}, author="groq", model="mock-writer")


def test_actual_structure_and_command_repetition(example: tuple[dict, list[dict]]) -> None:
    draft, _ = example
    signals = {"findings": []}
    info = profile(draft)
    assert info["shape"] == [3, 3, 3, 3]
    assert info["orders"] == 3 and info["sentence_sd"] > 0
    errors, _ = style_notes(draft, [draft, draft], info, signals)
    assert any("композиции" in e for e in errors)
    assert any("лида" in e for e in errors)
    assert any("первого абзаца" in e for e in errors)
    assert any("приглашения" in e for e in errors)
    errors, _ = style_notes(draft, [draft] * 3, info, signals)
    assert any("Четвёртый" in e for e in errors)
    draft["sections"][0]["steps"].append("Проверьте форму. Сверьте номер. Попросите отчёт.")
    assert any("команд" in e for e in style_notes(draft, [], profile(draft), signals)[0])


def test_local_findings_reach_writer_and_do_not_approve(
    db: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db)
    events = []

    class Tracked(SampleWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert not db.in_transaction
            events.append(task)
            if task == "revise":
                context = json.loads(prompt.split("\nДАННЫЕ\n")[1])
                assert any("точный сигнал" in hint for hint in context["feedback"]["style"])
                assert not db.execute("SELECT reviewer FROM articles").fetchone()[0]
            return super().ask(task, prompt, exclude=exclude)

    def soft(text: str, plain_text: bool) -> dict:
        return {
            "features_total": 6 if "revise" not in events else 0,
            "categories_total": 2,
            "findings": [{"pattern": "точный сигнал", "samples": [{"fragment": "Учебная фраза"}]}],
        }

    monkeypatch.setattr("dzen.quality.analyze", soft)
    aid = process(db, Tracked(), "demo", demo=True)
    assert events == ["notes", "outline", "write", "revise", "review"]
    checks = db.execute("SELECT report,reviewed_draft FROM checks ORDER BY revision").fetchall()
    assert checks[0][1] and json.loads(checks[0][0])["review"] is None
    assert json.loads(checks[0][0])["local_only"] and not json.loads(checks[0][0])["approved"]
    assert article(db, aid)["state"] == "accepted" and json.loads(checks[1][0])["approved"]


def test_pattern_context_has_no_other_copy(
    db: Connection, example: tuple[dict, list[dict]]
) -> None:
    prior = recent_patterns(db, 2)
    assert prior and prior[0]["paragraphs_by_section"] == [3, 3, 3, 3]
    assert example[0]["title"] not in encode(prior)
    assert example[0]["cta"] not in encode(prior)
    assert recent_patterns(db, 1) == []


def test_long_column_and_many_headings_are_editable(example: tuple[dict, list[dict]]) -> None:
    from dzen.automation.editions import revised
    from dzen.editorial import MAX_SECTION_STEPS, MAX_SECTIONS, valid_draft

    draft, _ = example
    draft["sections"] = [
        {"heading": "Тема", "steps": ["Абзац"] * MAX_SECTION_STEPS} for _ in range(MAX_SECTIONS)
    ]
    assert valid_draft(draft)
    changed = revised(draft, f"{MAX_SECTIONS}.{MAX_SECTION_STEPS}", "Комментарий редактора.")
    assert changed["sections"][-1]["steps"][-1] == "Комментарий редактора."
    draft["sections"][-1]["steps"].append("Наверх")
    assert not valid_draft(draft)


def test_long_prompt_keeps_manuscript_and_complete_review_sources(
    example: tuple[dict, list[dict]],
) -> None:
    from dzen.automation.free import MAX_PROMPT
    from dzen.editorial import prompt, valid_draft
    from dzen.queue import Blocked

    sample, _ = example
    phrase = "Учебная фраза для проверки длины запроса и полной передачи текста."
    section = dict(heading="Тест", steps=[" ".join([phrase] * 3)] * 6)
    refs = [dict(url=f"https://example.org/ref{i}", body=(phrase + " ") * 36) for i in range(3)]
    evidence = [dict(url=r["url"], quote=phrase) for r in refs]
    draft = sample | {"sections": [section] * 5, "evidence": evidence}
    assert valid_draft(draft) and 6000 < profile(draft)["characters"] < 7000
    context = dict(topic="Тест", format="Расследование", sources=refs)
    starts = {i: phrase[:65] for i in range(1, 101)}
    question = prompt("review", context | {"article": draft, "scrutiny": starts})
    review = json.loads(question.split("\nДАННЫЕ\n")[1])
    assert len(question) <= MAX_PROMPT and len(review["scrutiny"]["1"]) < 65
    assert list(map(int, review["scrutiny"])) == list(starts)
    assert review["article"] == draft and review["sources"] == refs
    feedback = dict(issues=[phrase] * 60, style=[phrase] * 6)
    context.update(previous=draft, feedback=feedback)
    question = prompt("revise", context)
    revise = json.loads(question.split("\nДАННЫЕ\n")[1])
    assert len(question) <= MAX_PROMPT
    assert revise["previous"] == draft and revise["feedback"] == feedback
    for ref, original in zip(revise["sources"], refs, strict=True):
        assert ref["url"] == original["url"] and phrase in ref["body"]
        assert len(ref["body"]) < len(original["body"])
    for item in evidence:
        item["quote"] = "Эту фразу модель придумала."
    with pytest.raises(Blocked, match="не помещаются"):
        prompt("revise", context)
