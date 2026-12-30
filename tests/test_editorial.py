import json
from sqlite3 import Connection

import pytest

from dzen.demo import SampleWriter, seed
from dzen.editorial import article, prepare, structured
from dzen.providers import Reply, Unavailable
from dzen.queue import Blocked


def test_samples(db: Connection) -> None:
    seed(db)
    for i in range(3):
        aid = prepare(db, SampleWriter(), str(i), demo=True)
        a = article(db, aid)
        assert a["state"] == "reviewed" and a["reviewer"] != a["author"]
        assert prepare(db, SampleWriter(), str(i), demo=True) == aid
        assert json.loads(a["draft"])["evidence"]
        assert len(json.loads(a["outline"])["plan"]) > 2
        with pytest.raises(Blocked):
            prepare(db, SampleWriter(), str(i))


def test_resume_review(db: Connection) -> None:
    seed(db)

    class Same(SampleWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            if task == "review":
                return Reply("{}", exclude, "same")
            return super().ask(task, prompt, exclude=exclude)

    with pytest.raises(Blocked):
        prepare(db, Same(), "a", demo=True)
    assert article(db, 1)["state"] == "draft"
    assert prepare(db, SampleWriter(), "a", demo=True) == 1
    assert article(db, 1)["state"] == "reviewed"


@pytest.mark.parametrize("data", ["[]", "not JSON", "{} extra"])
def test_malformed(data: str) -> None:
    with pytest.raises(Unavailable):
        structured(Reply(data, "bad", "bad"))


def test_review_does_not_drop_objects() -> None:
    from dzen.editorial import parse_review
    from dzen.providers import InvalidReply

    def reply(issue: dict) -> Reply:
        data = {"approved": False, "issues": [issue], "unsupported": []}
        return Reply(json.dumps(data), "gemini", "model")

    obj = parse_review(reply(dict(fragment="Шаг", reason="Нет примера")))
    assert obj["issues"] == ["«Шаг» — Нет примера"] and not obj["approved"]
    with pytest.raises(InvalidReply):
        parse_review(reply(dict(reason="Нет примера")))


def test_composition_rotates_within_category(db: Connection) -> None:
    from dzen.editorial import choose_format

    seed(db)
    assert choose_format(db, "CRM") == "Расследование"
    prepare(db, SampleWriter(), "x", notes_only=True)
    assert choose_format(db, "CRM") == "Две версии события"


def test_outline_rejects_repeated_format_instructions(db: Connection) -> None:
    from dzen.providers import InvalidReply

    seed(db)

    class Echo(SampleWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            if task == "outline":
                return Reply('{"plan":["Задача","действие","проверка результата"]}', "test", "echo")
            return super().ask(task, prompt, exclude=exclude)

    with pytest.raises(InvalidReply):
        prepare(db, Echo(), "x", demo=True)
    assert article(db, 1)["state"] == "noted" and not article(db, 1)["draft"]


def test_edit_requires_unreviewed_cloud_draft(db: Connection) -> None:
    from dzen.quality import edit_draft, process

    seed(db)
    aid = prepare(db, SampleWriter(), "x", demo=True, draft_only=True)
    before = article(db, aid)["draft"]
    edited = json.loads(before)
    edited["cta"] = "Обсудите схему приёма заказов без личных данных."
    with pytest.raises(Blocked):
        edit_draft(db, aid, before, edited, contributor="Автор")
    with db:
        db.execute("UPDATE articles SET demo=0,author='groq',model='openai/gpt-oss-20b'")
    for old, new in ((before + " ", edited), (before, edited | {"evidence": []})):
        with pytest.raises(Blocked):
            edit_draft(db, aid, old, new, contributor="Автор")
    edit_draft(db, aid, before, edited, contributor="Автор")
    assert db.execute("SELECT previous_draft FROM editorial_edits").fetchone()[0] == before
    changed = article(db, aid)
    assert changed["state"] == "draft" and changed["author"] == "groq" and not changed["review"]

    class SameModel:
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            return Reply("{}", "openrouter", "openai/gpt-oss-20b:free")

    with pytest.raises(Blocked, match="Независимая"):
        prepare(db, SameModel(), "x")

    class Reader:
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert task == "review" and exclude == "groq" and edited["cta"] in prompt
            return Reply(
                '{"approved":false,"issues":["Исправить"],"unsupported":[]}', "gemini", "other"
            )

    assert process(db, Reader(), "x", single_pass=True) == aid
    assert article(db, aid)["state"] == "revision"
    with pytest.raises(Blocked):
        edit_draft(db, aid, changed["draft"], json.loads(before), contributor="Автор")
    revised = edited | {"cta": "Обсудите обезличенный пример на консультации."}
    edit_draft(db, aid, changed["draft"], revised, contributor="Автор", revision=True)
    row = article(db, aid)
    assert row["state"] == "draft" and row["review"] is None and row["revisions"] == 1
    assert db.execute("SELECT COUNT(*) FROM checks").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM editorial_edits").fetchone()[0] == 2


@pytest.mark.parametrize("concurrent", [False, True])
def test_automatic_rewrite_archives_the_reviewed_text_and_preserves_owner_changes(
    db: Connection, concurrent: bool
) -> None:
    from dzen.editorial import encode
    from dzen.quality import edit_draft, process, report
    from tests.fixtures import FixtureWriter

    seed(db)

    class Reject(FixtureWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert not db.in_transaction
            if task == "review":
                return Reply(
                    encode({"approved": False, "issues": ["Уточнить действие"], "unsupported": []}),
                    "gemini",
                    "mock-review",
                )
            return super().ask(task, prompt, exclude=exclude)

    aid = process(db, Reject(), "slot", single_pass=True)
    before = article(db, aid)
    assert before["state"] == "revision"
    original = before["draft"]
    owner = json.loads(original) | {"cta": "Обсудите схему приёма заказов без личных данных."}
    cloud = json.loads(original) | {"cta": "Обсудите обезличенный пример на консультации."}
    assert db.execute("SELECT reviewed_draft FROM checks").fetchone()[0] == original
    if not concurrent:
        # Версия 007.2 могла ждать доработки ещё до появления столбца reviewed_draft.
        with db:
            db.execute("UPDATE checks SET reviewed_draft=NULL")

    class Writer(FixtureWriter):
        def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
            assert not db.in_transaction
            if task == "revise":
                if concurrent:
                    edit_draft(db, aid, original, owner, contributor="Автор", revision=True)
                return Reply(encode(cloud), "groq", "mock-writer")
            assert task == "review" and exclude == "groq"
            return super().ask(task, prompt, exclude=exclude)

    if concurrent:
        with pytest.raises(Blocked, match="изменились"):
            process(db, Writer(), "slot")
        assert article(db, aid)["state"] == "draft"
        assert article(db, aid)["draft"] == encode(owner)
        assert not db.in_transaction
    assert process(db, Writer(), "slot") == aid
    final = article(db, aid)
    assert final["draft"] == encode(owner if concurrent else cloud)
    assert final["state"] == "accepted" and final["reviewer"] == "gemini"
    checks = db.execute("SELECT reviewed_draft FROM checks ORDER BY revision")
    assert [r[0] for r in checks] == [original, None]
    assert all("reviewed_draft" not in check for check in report(db, aid)["checks"])
