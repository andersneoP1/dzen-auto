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


def test_composition_rotates_within_category(db: Connection) -> None:
    from dzen.editorial import choose_format

    seed(db)
    assert choose_format(db, "CRM") == "Инструкция"
    prepare(db, SampleWriter(), "x", demo=True)
    assert choose_format(db, "CRM") == "Вопросы и ответы"
