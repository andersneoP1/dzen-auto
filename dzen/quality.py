"""Редакционный допуск. Необработанный или отклонённый текст нельзя собрать."""

import hashlib
import json
import re
from sqlite3 import Connection, Row

import httpx
from humanizer_ru.scan_soft_signals import analyze
from rapidfuzz import fuzz

from .assignments import CONTROL, SERIES
from .editorial import MAX_DRAFT_LENGTH, article, encode, prepare, sources, valid_draft
from .facts import CLAIM, FACT, example_basis, labour_errors, prose, requires_evidence, scrutiny
from .privacy import PRIVATE
from .providers import TEXT_PROVIDERS, Unavailable, Writer
from .queue import Blocked
from .reading import profile, reading_parts, style_notes
from .research import public_url
from .semantics import concepts, signature, similarity

MAX_REVISIONS = 2
CLICHE = re.compile(
    r"в современном мире|уникальн|на сегодняшний день|ни для кого не секрет|вывед\w* на новый уровень|следует отметить|важно понимать|таким образом|инновационн|в эпоху|это не просто|революционн|в заключение|подвед[её]м итоги|давайте разбер[её]мся|погрузимся|неотъемлемой частью|мощный инструмент|в рамках данной статьи|как языковая модель|вот (?:ваша|готовая) статья|раскр[оы]йте потенциал|стоит отметить|играет ключевую роль",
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
        try:
            public_url(url)
        except ValueError:
            errors.append("Недопустимый адрес источника")
        if PRIVATE.search(quote):
            errors.append("Контактные данные в цитате")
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


FILLERS = set(
    "это очень просто также конечно весьма довольно вообще именно буквально действительно безусловно фактически очевидно несомненно поистине".split()
)
NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
COUNT = re.compile(r"\b(\d+)\s+(?:шаг(?:а|ов)?|раздел(?:а|ов)?|пункт(?:а|ов)?)\b", re.I)


def numbers(draft: dict, quotes: dict[str, str]) -> list[dict]:
    """Совпадение одной цифры в источнике ещё не подтверждает связанное утверждение."""
    result = []
    paragraphs = [False, False, False]
    for section in draft["sections"]:
        paragraphs.extend([False, *([True] * len(section["steps"]))])
    for position, part in enumerate([draft["title"], *prose(draft)]):
        basis = example_basis(part) if paragraphs[position] else None
        for match in NUMBER.finditer(part):
            reason = basis
            if part in quotes:
                reason = quotes[part]
            elif any(
                url.startswith("https://helpdesk.bitrix24.ru/") for url in quotes.values()
            ) and any(
                name.start(1) == match.start() for name in re.finditer(r"\bБитрикс(24)\b", part)
            ):
                reason = "часть названия Битрикс24 в справке продукта"
            elif position == 0 and any(
                n.start(1) == match.start() and n.group(1) == str(len(draft["sections"]))
                for n in COUNT.finditer(part)
            ):
                reason = "число разделов"
            result.append(dict(number=match.group(), part=position, basis=reason))
    for quote, url in quotes.items():
        result.extend(dict(number=n, part="цитата", basis=url) for n in NUMBER.findall(quote))
    return result


def duplicates(draft: dict, history: list[dict], semantic: bool) -> dict:
    best = {"id": None, "title": None, "similarity": 0.0, "field": None}

    def abstract(obj: dict) -> str:
        return " ".join([obj["description"], *(s["heading"] for s in obj["sections"])])

    for old in history:
        scores = {
            "заголовок": similarity(draft["title"], old["title"], semantic=semantic),
            "композиция": similarity(abstract(draft), abstract(old), semantic=semantic),
            "текст": fuzz.ratio(signature(" ".join(prose(draft))), signature(" ".join(prose(old))))
            / 100,
            "слова заголовка": fuzz.ratio(signature(draft["title"]), signature(old["title"])) / 100,
        }
        limits = {"заголовок": 0.87, "композиция": 0.92, "текст": 0.85, "слова заголовка": 0.86}
        for field, score in scores.items():
            duplicate = score >= limits[field]
            if (duplicate and not best.get("duplicate")) or (
                duplicate == bool(best.get("duplicate")) and score > best["similarity"]
            ):
                best = dict(
                    id=old.get("id"),
                    title=old["title"],
                    field=field,
                    similarity=round(score, 4),
                    threshold=limits[field],
                    duplicate=duplicate,
                )
    return dict(
        compared=len(history),
        method="MiniLM + словарь" if semantic else "словарь",
        nearest=best if history else None,
        duplicate=bool(best.get("duplicate")),
    )


def evaluate(
    draft: dict,
    refs: list[dict],
    review: dict | None,
    history: list[dict],
    *,
    topic: str = "",
    lt: bool = False,
    semantic: bool = False,
    preflight: bool = False,
) -> dict:
    """Без независимой рецензии допустим только диагностический режим сравнения."""
    if not valid_draft(draft):
        return {"errors": ["Неверная структура или отсутствуют источники"], "approved": False}
    errors = []
    evidence = []
    quotes = {}
    for evidence_item in draft["evidence"]:
        issues = evidence_errors({"evidence": [evidence_item]}, refs)
        if not issues:
            quotes[evidence_item["quote"]] = evidence_item["url"]
        evidence.append({**evidence_item, "matched": not issues})
    errors.extend(evidence_errors(draft, refs))
    if any(item.title == topic and item.sources == refs for item in CONTROL) and set(
        quotes.values()
    ) != {ref["url"] for ref in refs}:
        errors.append(
            "Для контрольной статьи нужны точные выдержки из обоих закреплённых документов"
        )
    if len(quotes) != len(evidence):
        errors.append("Перепроверьте цитаты и исключите одинаковые выдержки")
    if review is not None and (
        review.get("approved") is not True
        or review.get("issues") != []
        or review.get("unsupported") != []
    ):
        errors.append("Нет одобрения независимого редактора")
    title = draft["title"]
    parts = prose(draft)
    text = "\n".join(reading_parts(draft))
    if not 22 <= len(title) <= 75 or not 75 <= len(draft["description"]) <= 220:
        errors.append("Исправьте заголовок и анонс")
    if title.isupper() or re.search(
        r"срочно|шок|сенсаци|вы не поверите|секрет успеха|скрывают от вас|взорв[её]т|пока не поздно|[!?]{2}",
        title,
        re.I,
    ):
        errors.append("Уберите кликбейт из заголовка")
    if topic and not concepts(topic) & concepts(text):
        errors.append("Текст не связан с выбранной темой")
    for item in evidence:
        if not concepts(item["quote"]) & concepts(text + " " + topic):
            errors.append("Нет связи цитаты с задачей статьи")
    digits = numbers(draft, quotes)
    if any(n["basis"] is None for n in digits):
        errors.append("Обоснуйте числа цитатой, количеством разделов или верным условным расчётом")
    risk_words = list(
        dict.fromkeys(
            m.group()
            for p in [title, *parts]
            if p not in quotes and not example_basis(p)
            for pattern in (CLAIM, FACT)
            for m in pattern.finditer(p)
        )
    )
    if risk_words or PRIVATE.search(text):
        errors.append("Возможное утверждение вне цитаты или контактные данные")
    if any(quote in text for quote in quotes):
        errors.append("Перенесите дословные технические выдержки из прозы в evidence")
    candidates = scrutiny(draft)
    judgments = set(review.get("judgments", [])) if review and review.get("owner") else set()
    unsupported = [
        sentence
        for i, sentence in enumerate(candidates, 1)
        if requires_evidence(sentence)
        or (i not in judgments and not (preflight and review is None))
    ]
    if unsupported:
        errors.append("Отделите факты от суждений, уберите неподтверждённые утверждения")
    if CLICHE.search(text):
        errors.append("Уберите штампы и общие фразы")
    if GRAMMAR.search(text) or any(p[0].islower() for p in [title, *parts]):
        errors.append("Проверьте орфографию и пунктуацию")
    words = re.findall(r"\b\w+\b", text.lower())
    if len(draft["sections"]) < 2 or len(words) < 170:
        errors.append("Нужен содержательный разбор от двух частей и 170 слов")
    errors.extend(labour_errors(draft, topic))
    fillers = sum(w in FILLERS for w in words) / max(1, len(words))
    if fillers > 0.05:
        errors.append("Уберите лишние вводные слова")
    soft = analyze(text, plain_text=True)
    features = profile(draft)
    style_errors, hints = style_notes(draft, history, features, soft)
    errors.extend(style_errors)
    if risk_words:
        hints.append(
            "Проверьте фразы с маркерами неподтверждённых фактов и обещаний · "
            + ", ".join(word[:32] for word in risk_words[:10])
        )
    if soft["features_total"] >= 6 and soft["categories_total"] >= 2:
        errors.append("Переработайте шаблонные обороты и композицию")
    repeated = []
    signatures = []
    for index, part in enumerate(parts):
        if len(part.split()) > 85 or len(re.findall(r"[.!?](?:\s|$)", part)) > 7:
            errors.append("Сократите длинные абзацы")
        sig = signature(part)
        for previous, other in enumerate(signatures):
            if (sig and fuzz.ratio(sig, other) >= 88) or (
                len(sig.split()) >= 5 and similarity(part, parts[previous]) >= 0.95
            ):
                repeated.append([previous + 1, index + 1])
        signatures.append(sig)
    if repeated:
        errors.append("Повтор мысли внутри материала")
    archive = duplicates(draft, history, semantic)
    if archive["duplicate"]:
        errors.append("Материал повторяет принятую статью")
    if lt:
        errors.extend(grammar(text))
    return dict(
        version=3,
        reading=features,
        guidance=hints,
        scrutiny=candidates,
        errors=list(dict.fromkeys(errors)),
        approved=not errors and review is not None,
        metrics=dict(
            words=len(words),
            title_length=len(title),
            description_length=len(draft["description"]),
            sections=len(draft["sections"]),
            paragraphs=len(parts) - 2 - len(draft["sections"]),
            filler_share=round(fillers, 4),
        ),
        evidence=evidence,
        numbers=digits,
        review=review,
        archive=archive,
        unsupported=unsupported,
        repeated_parts=repeated,
        humanizer=soft,
        languagetool=lt,
    )


def assess(
    draft: dict, refs: list[dict], review: dict, history: list[dict], *, lt: bool = False
) -> list[str]:
    return evaluate(draft, refs, review, history, lt=lt)["errors"]


def fingerprint(row: Row) -> str:
    return hashlib.sha256(
        encode(
            [
                row[k]
                for k in ("topic_id", "draft", "author", "reviewer", "review", "format", "demo")
            ]
        ).encode()
    ).hexdigest()


def sources_hash(refs: list[dict]) -> str:
    return hashlib.sha256(encode(refs).encode()).hexdigest()


def report(db: Connection, aid: int) -> dict:
    row = article(db, aid)
    results = []
    for check in db.execute("SELECT * FROM checks WHERE article_id=? ORDER BY revision", (aid,)):
        details = json.loads(check["report"])
        if isinstance(details, list):
            details = {"version": 1, "errors": details}
        results.append({"revision": check["revision"], "checked": check["checked"], **details})
    audit = None
    admission = False
    if row["state"] == "accepted":
        try:
            verified(db, aid)
            admission = True
            if not results or results[-1]["version"] == 1:
                audit = evaluate(
                    json.loads(row["draft"]),
                    sources(db, row["topic_id"]),
                    json.loads(row["review"]),
                    [],
                    topic=row["topic"],
                )
        except Blocked:
            pass
    return dict(
        article_id=aid,
        topic=row["topic"],
        format=row["format"],
        demo=bool(row["demo"]),
        state=row["state"],
        text_verified=admission,
        legacy_diagnostics=audit,
        requires_author_review=True,
        images=[
            dict(r)
            for r in db.execute(
                "SELECT role,origin,license,width,height FROM assets WHERE article_id=?", (aid,)
            )
        ],
        checks=results,
    )


def verified(db: Connection, aid: int) -> Row:
    row = article(db, aid)
    if (
        row["state"] != "accepted"
        or row["approved_hash"] != fingerprint(row)
        or row["quality"] != "[]"
        or row["author"] == row["reviewer"]
    ):
        raise Blocked("Нет действующего допуска")
    saved = db.execute(
        "SELECT report FROM checks WHERE article_id=? AND revision=?", (aid, row["revisions"])
    ).fetchone()
    if saved:
        details = json.loads(saved[0])
        if isinstance(details, dict) and any(
            key in details and details[key] != row[key]
            for key in ("author", "model", "reviewer", "reviewer_model")
        ):
            raise Blocked("Маршрут или модель не совпадают с сохранённой проверкой")
    refs = sources(db, row["topic_id"])
    if (row["sources_hash"] and sources_hash(refs) != row["sources_hash"]) or evidence_errors(
        json.loads(row["draft"]), refs
    ):
        raise Blocked("Утрачен источник")
    return row


def edition_revision(db: Connection, row: Row) -> int:
    start = db.execute(
        "SELECT coalesce(max(last_revision)+1,0) FROM rejected_editions WHERE article_id=?",
        (row["id"],),
    ).fetchone()[0]
    return row["revisions"] - start


def recommission(db: Connection, aid: int, expected: str, brief: str) -> None:
    """По отдельному заданию редактора начать новый план, сохранив отклонённую редакцию."""
    if not 60 <= len(brief.strip()) <= 1200 or PRIVATE.search(brief):
        raise Blocked("Нужно новое задание без закрытых данных")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = article(db, aid)
        slot = db.execute("SELECT slot FROM topics WHERE id=?", (row["topic_id"],)).fetchone()[0]
        item = next((i for i in SERIES if i.slot == slot and i.title == row["topic"]), None)
        if (
            row["demo"]
            or row["state"] != "rejected"
            or row["draft"] != expected
            or row["author"] not in TEXT_PROVIDERS
            or not item
            or item.sources != sources(db, row["topic_id"])
            or edition_revision(db, row) != MAX_REVISIONS
            or not db.execute(
                """SELECT 1 FROM checks WHERE article_id=? AND revision=?
                   AND json_extract(report,'$.approved')=0""",
                (aid, row["revisions"]),
            ).fetchone()
            or db.execute(
                "SELECT 1 FROM rejected_editions WHERE article_id=? AND new_brief=?", (aid, brief)
            ).fetchone()
        ):
            raise Blocked("Для нового задания нужна отклонённая редакция серии")
        db.execute(
            """INSERT INTO rejected_editions(article_id,last_revision,snapshot,new_brief)
               VALUES(?,?,?,?)""",
            (aid, row["revisions"], encode(dict(row)), brief),
        )
        db.execute(
            """UPDATE articles SET state='noted',revisions=revisions+1,outline=NULL,draft=NULL,
               author=NULL,model=NULL,review=NULL,reviewer=NULL,reviewer_model=NULL,quality=NULL
               WHERE id=?""",
            (aid,),
        )
        db.execute("UPDATE topics SET state='assigned' WHERE id=?", (row["topic_id"],))


def edit_draft(
    db: Connection,
    aid: int,
    expected: str,
    draft: dict,
    *,
    contributor: str,
    revision: bool = False,
) -> None:
    """Редакторская правка до рецензии. Храним исходный ответ только в рабочей БД."""
    row = article(db, aid)
    if (
        row["demo"]
        or row["state"] != ("revision" if revision else "draft")
        or bool(row["review"]) != revision
        or row["author"] not in TEXT_PROVIDERS
        or not row["draft"]
        or row["draft"] != expected
        or contributor not in ("Codex", "Автор")
    ):
        raise Blocked("Нужен актуальный облачный черновик до рецензии")
    if revision and not (
        1 <= edition_revision(db, row) <= MAX_REVISIONS
        and db.execute(
            """SELECT 1 FROM checks WHERE article_id=? AND revision=?
               AND json_extract(report,'$.approved')=0""",
            (aid, row["revisions"] - 1),
        ).fetchone()
    ):
        raise Blocked("Для доработки нужен сохранённый разбор предыдущей версии")
    text = encode(draft)
    refs = sources(db, row["topic_id"])
    if (
        text == expected
        or len(text) > MAX_DRAFT_LENGTH
        or PRIVATE.search(text)
        or not valid_draft(draft)
        or evaluate(draft, refs, None, [], topic=row["topic"], preflight=True)["errors"]
    ):
        raise Blocked("Исправьте текст и сверьте источники перед рецензией")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if article(db, aid) != row or sources(db, row["topic_id"]) != refs:
            raise Blocked("Черновик или источники изменились")
        if not db.execute(
            """INSERT INTO editorial_edits(article_id,revision,previous_draft,edited_hash,contributor)
               VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING""",
            (
                aid,
                row["revisions"],
                expected,
                hashlib.sha256(text.encode()).hexdigest(),
                contributor,
            ),
        ).rowcount:
            raise Blocked("Эта версия уже отредактирована")
        db.execute(
            """UPDATE articles SET draft=?,state='draft',reviewer=NULL,reviewer_model=NULL,review=NULL
               WHERE id=?""",
            (text, aid),
        )


def process(
    db: Connection,
    writer: Writer,
    slot: str,
    *,
    demo: bool = False,
    lt: bool = False,
    semantic: bool = False,
    single_pass: bool = False,
) -> int:
    while True:
        aid = prepare(db, writer, slot, demo=demo, draft_only=True)
        row = article(db, aid)
        if row["state"] == "accepted":
            verified(db, aid)
            return aid
        if row["state"] not in ("draft", "reviewed"):
            raise Blocked("Отклонённая статья")
        history = [
            json.loads(r["draft"]) | {"id": r["id"]}
            for r in db.execute(
                "SELECT id,draft FROM articles WHERE state='accepted' AND demo=? ORDER BY id DESC",
                (demo,),
            )
        ]
        refs = sources(db, row["topic_id"])
        draft = json.loads(row["draft"])
        # Очевидная локальная ошибка не расходует запрос рецензента. Суждения
        # остаются на независимую проверку. Последнюю версию всегда рецензируем.
        local = row["state"] == "draft"
        review = None if local else json.loads(row["review"])
        details = evaluate(
            draft,
            refs,
            review,
            history,
            lt=lt and not local,
            semantic=semantic,
            topic=row["topic"],
            preflight=local,
        )
        if local and (not details["errors"] or edition_revision(db, row) >= MAX_REVISIONS):
            prepare(db, writer, slot, demo=demo)
            continue
        details["local_only"] = local
        details.update(
            author=row["author"],
            model=row["model"],
            reviewer=row["reviewer"],
            reviewer_model=row["reviewer_model"],
            fingerprint=fingerprint(row),
        )
        errors = details["errors"]
        summary = encode(errors)
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = article(db, aid)
            if (
                current["state"] != row["state"]
                or fingerprint(current) != fingerprint(row)
                or db.execute(
                    "SELECT count(*) FROM articles WHERE state='accepted' AND demo=?", (demo,)
                ).fetchone()[0]
                != len(history)
            ):
                continue
            if refs != sources(db, row["topic_id"]):
                raise Blocked("Источники изменены во время проверки")
            db.execute(
                "INSERT INTO checks(article_id,revision,report,reviewed_draft) VALUES(?,?,?,?)",
                (aid, row["revisions"], encode(details), row["draft"] if errors else None),
            )
            if details["approved"] and not local:
                db.execute(
                    "UPDATE articles SET state='accepted',quality=?,approved_hash=?,sources_hash=? WHERE id=?",
                    (summary, fingerprint(row), sources_hash(refs), aid),
                )
                db.execute("UPDATE topics SET state='accepted' WHERE id=?", (row["topic_id"],))
                return aid
            if edition_revision(db, row) < MAX_REVISIONS:
                review = dict(review or {})
                review["local"] = errors
                review["style"] = details["guidance"]
                review.pop("judgments", None)
                review["statements"] = [s[:130] for s in details["unsupported"][:5]]
                review["unverified_numbers"] = [
                    n["number"] for n in details["numbers"] if not n["basis"]
                ][:10]
                db.execute(
                    "UPDATE articles SET state='revision',quality=?,review=?,revisions=revisions+1 WHERE id=?",
                    (summary, encode(review), aid),
                )
                if single_pass:
                    return aid
                continue
            db.execute("UPDATE articles SET state='rejected',quality=? WHERE id=?", (summary, aid))
            db.execute("UPDATE topics SET state='rejected' WHERE id=?", (row["topic_id"],))
        raise Blocked("Материал отклонён после двух доработок")
