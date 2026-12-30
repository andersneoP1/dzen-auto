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
