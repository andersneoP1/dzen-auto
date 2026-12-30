"""Редакционный допуск. Необработанный или отклонённый текст нельзя собрать."""

import hashlib
import json
import re
from sqlite3 import Connection, Row
from typing import Any

import httpx
from rapidfuzz import fuzz

from .editorial import article, encode, prepare, sources, valid_draft
from .providers import Unavailable, Writer
from .queue import Blocked
from .semantics import morph, signature

MAX_REVISIONS = 2
CLICHE = re.compile(
    r"в современном мире|уникальн|на сегодняшний день|ни для кого не секрет|вывед\w* на новый уровень|следует отметить|важно понимать|таким образом|инновационн|в эпоху|это не просто|революционн",
    re.I,
)
CLAIM = re.compile(
    r"\d|[%₽$@<>]|https?://|\b(гарант\w*|окуп\w*|всегда|никогда|обязан\w*|доказан\w*|статистик\w*|закон\w*|удво\w*|увелич\w*|ускоря\w*|сокраща\w*|уменьша\w*|улучш\w*|исключает|обеспечива\w*|снижает|повышает|наш\w*|отзыв\w*|кейс\w*|миллион\w*|рубл\w*|выручк\w*|прибыл\w*|экономит|лучший|бесплатн\w*|процент\w*|обеща\w*)\b",
    re.I,
)
GRAMMAR = re.compile(
    r"\b([а-яё]{2,})\s+\1\b|\s[,!.?]|[,!?]{2}|  |\b(ихний|вообщем|ложите|придти|будующ\w*|сдесь|попробуйте сделать попытку)\b",
    re.I,
)


def evidence_errors(draft: dict, refs: list[dict]) -> list[str]:
    lookup = {r["url"]: r["body"] for r in refs}
    seen = set()
    errors = []
    for item in draft["evidence"]:
        url, quote = item["url"], item["quote"]
        body = " ".join(lookup.get(url, "").split())
        sentences = re.split(r"(?<=[.!?])\s+", body)
        if (
            url in seen
            or quote not in sentences
            or not 5 <= len(quote.split()) <= 24
            or not quote.endswith((".", "?", "!"))
        ):
            errors.append("Цитата не подтверждена полным предложением по указанной ссылке")
        seen.add(url)
    return errors


def prose(draft: dict) -> list[str]:
    return [draft["description"], draft["cta"]] + [
        s for sec in draft["sections"] for s in (sec["heading"], *sec["steps"])
    ]


def grammar(text: str) -> list[str]:
    """Опциональный локальный сервер, внешний API не используется."""
    try:
        with httpx.Client(timeout=25, trust_env=False) as client:
            response = client.post(
                "http://127.0.0.1:8081/v2/check", data={"language": "ru-RU", "text": text}
            )
            response.raise_for_status()
            return ["LanguageTool " + str(m["rule"]["id"]) for m in response.json()["matches"][:8]]
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        raise Unavailable("Не ответил локальный LanguageTool") from None


def assess(
    draft: dict, refs: list[dict], review: dict, history: list[dict], *, lt: bool = False
) -> list[str]:
    if not valid_draft(draft):
        return ["Неверная структура или отсутствуют источники"]
    errors = evidence_errors(draft, refs)
    if (
        review.get("approved") is not True
        or review.get("issues") != []
        or review.get("unsupported") != []
    ):
        errors.append("Нет одобрения независимого редактора")
    title = draft["title"]
    parts = prose(draft)
    text = "\n".join([title, *parts])
    if (
        not re.match("^(Как|Что) ", title)
        or not 22 <= len(title) <= 75
        or not 75 <= len(draft["description"]) <= 165
    ):
        errors.append("Исправьте заголовок и анонс")
    if CLAIM.search(text):
        errors.append("Возможное утверждение вне цитаты")
    if CLICHE.search(text):
        errors.append("Уберите штампы и общие фразы")
    if GRAMMAR.search(text) or any(not p[0].isupper() for p in parts):
        errors.append("Проверьте орфографию и пунктуацию")
    if (
        len(draft["sections"]) < 3
        or len(text.split()) < 170
        or any(len(sec["steps"]) < 2 for sec in draft["sections"])
    ):
        errors.append("Не хватает конкретных шагов")
    if not re.search("свер|сравн|сопостав|убедит|проверь", text, re.I) or not re.search(
        "если|при сбое|в случае", text, re.I
    ):
        errors.append("Нужны критерий проверки и действие при сбое")
    if (
        sum(
            w.lower()
            in {
                "это",
                "очень",
                "просто",
                "также",
                "конечно",
                "весьма",
                "довольно",
                "вообще",
                "именно",
            }
            for w in text.split()
        )
        > len(text.split()) * 0.05
    ):
        errors.append("Уберите лишние вводные слова")
    signatures = []
    for part in parts:
        first = part.split()[0].strip(".,")
        if not any({"impr", "plur"} in p.tag for p in morph().parse(first)) or re.search(
            r"[.!?].|[\n;]", part
        ):
            errors.append("Оставьте одно действие в повелительной форме")
        if len(part.split()) > 32:
            errors.append("Сократите длинные предложения")
        sig = signature(part)
        if any(fuzz.ratio(sig, other) >= 85 for other in signatures):
            errors.append("Повтор мысли внутри материала")
        signatures.append(sig)
    for old in history:
        if (
            fuzz.ratio(signature(title), signature(old["title"])) >= 84
            or fuzz.ratio(signature(text), signature(" ".join(prose(old)))) >= 85
        ):
            errors.append("Материал повторяет выпущенную статью")
            break
    if lt:
        errors.extend(grammar(text))
    return list(dict.fromkeys(errors))


def fingerprint(row: Row) -> str:
    return hashlib.sha256(
        encode(
            [
                row[k]
                for k in ("topic_id", "draft", "author", "reviewer", "review", "format", "demo")
            ]
        ).encode()
    ).hexdigest()


def verified(db: Connection, aid: int) -> Row:
    row = article(db, aid)
    if (
        row["state"] != "accepted"
        or row["approved_hash"] != fingerprint(row)
        or row["quality"] != "[]"
        or row["author"] == row["reviewer"]
    ):
        raise Blocked("Нет действующего допуска")
    if evidence_errors(json.loads(row["draft"]), sources(db, row["topic_id"])):
        raise Blocked("Утрачен источник")
    return row


def process(
    db: Connection, writer: Writer, slot: str, *, demo: bool = False, lt: bool = False
) -> int:
    while True:
        aid = prepare(db, writer, slot, demo=demo)
        row = article(db, aid)
        if row["state"] == "accepted":
            verified(db, aid)
            return aid
        if row["state"] != "reviewed":
            raise Blocked("Отклонённая статья")
        history = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT draft FROM articles WHERE state='accepted' ORDER BY id DESC LIMIT 100"
            )
        ]
        review: dict[str, Any] = json.loads(row["review"])
        errors = assess(
            json.loads(row["draft"]), sources(db, row["topic_id"]), review, history, lt=lt
        )
        report = encode(errors)
        with db:
            db.execute(
                "INSERT INTO checks(article_id,revision,report) VALUES(?,?,?)",
                (aid, row["revisions"], report),
            )
            if not errors:
                db.execute(
                    "UPDATE articles SET state='accepted',quality=?,approved_hash=? WHERE id=?",
                    (report, fingerprint(row), aid),
                )
                db.execute("UPDATE topics SET state='accepted' WHERE id=?", (row["topic_id"],))
                return aid
            if row["revisions"] < MAX_REVISIONS:
                review["local"] = errors
                db.execute(
                    "UPDATE articles SET state='revision',quality=?,review=?,revisions=revisions+1 WHERE id=?",
                    (report, encode(review), aid),
                )
                continue
            db.execute("UPDATE articles SET state='rejected',quality=? WHERE id=?", (report, aid))
            db.execute("UPDATE topics SET state='rejected' WHERE id=?", (row["topic_id"],))
        raise Blocked("Материал отклонён после двух доработок")
