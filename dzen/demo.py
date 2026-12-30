"""Статические редакционные примеры. Используются только с отдельной демонстрационной БД."""

import json
from sqlite3 import Connection

from .editorial import content, encode
from .providers import Reply
from .research import ingest
from .samples import SAMPLES

SAMPLE_REVIEW = {
    "approved": True,
    "issues": [],
    "unsupported": [],
    "owner": {"decision": "Учебное решение", "stakes": "Учебный риск", "limit": "Демонстрация"},
    "judgments": [],
}


def seed(db: Connection) -> None:
    for source in SAMPLES:
        ingest(db, source)


class SampleWriter:
    def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
        if task == "notes":
            return Reply("Проверить процесс на тестовых данных.", "sample", "offline")
        ctx = json.loads(prompt.split("\nДАННЫЕ\n", 1)[1])
        if task == "review":
            return Reply(
                encode(SAMPLE_REVIEW),
                "sample-review",
                "offline-review",
            )
        article = json.loads(content("examples.json"))[ctx["category"]]
        if task == "outline":
            return Reply(
                encode({"plan": [s["heading"] for s in article["sections"]]}), "sample", "offline"
            )
        ref = ctx["sources"][0]
        article["evidence"] = [{"url": ref["url"], "quote": ref["body"]}]
        return Reply(encode(article), "sample", "offline")
