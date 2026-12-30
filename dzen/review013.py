"""Сравнение контрольных материалов. Никаких внешних черновиков и подмен кадров."""

import hashlib
import json
import re
import time
from dataclasses import asdict
from pathlib import Path
from sqlite3 import Connection

from humanizer_ru.scan_soft_signals import analyze
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .assignments import CONTROL, SERIES, Assignment
from .config import TEXT_PROVIDERS, Settings
from .editorial import article, sources, valid_draft
from .facts import arithmetic
from .providers import BudgetGuard, independent, usage_summary
from .quality import evaluate, evidence_errors, report
from .queue import Blocked
from .reading import profile, reading_parts
from .review import make_entry, public_text, write_bundle
from .visuals import LICENSES, ROLES, concepts

FOLDER = "review-013"
MEMBER = re.compile(
    r"index\.html|(?:report|sources|usage|comparison)\.json|"
    r"articles/0[1-3]\.(?:json|txt)|versions/0[1-3]-[1-3]\.txt|"
    r"images/0[1-3]-(?:cover|detail)\.webp|"
    r"before/0[1-5]\.json|before/images/0[1-5]-(?:cover|detail)\.webp"
)


def measurements(draft: dict) -> dict:
    text = "\n".join(reading_parts(draft))
    result = profile(draft)
    calculations = arithmetic(draft)
    return result | dict(
        sections=len(result["shape"]),
        paragraphs=sum(result["shape"]),
        calculations=sum(c["standalone"] for c in calculations),
        correct_expressions=len(calculations),
        arithmetic=calculations,
        style_signals=analyze(text, plain_text=True)["features_total"],
    )


def baseline(folder: Path, bundle: dict[str, bytes]) -> list[dict]:
    """Загружаем ровно пять известных образцов при их наличии. Код и ссылки из отчёта не исполняются."""
    previous = []
    for number, item in enumerate(SERIES, 1):
        path = folder / "articles" / f"{number:02}.json"
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 500_000:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        draft = data.get("draft")
        if (
            data.get("approved") is not True
            or data.get("topic") != item.title
            or data.get("refs") != item.sources
            or not isinstance(draft, dict)
            or not valid_draft(draft)
            or evidence_errors(draft, item.sources)
        ):
            continue
        images = {}
        for role in ROLES:
            asset = data.get("images", {}).get(role, {})
            name = f"images/{number:02}-{role}.webp"
            file = folder / name
            if (
                asset.get("src") != name
                or asset.get("origin") != "cloudflare"
                or asset.get("license") != LICENSES["cloudflare"]
                or not file.is_file()
                or file.is_symlink()
                or file.stat().st_size > 16_000_000
            ):
                continue
            raw = file.read_bytes()
            if hashlib.sha256(raw).hexdigest() != asset["sha256"]:
                continue
            bundle["before/" + name] = raw
            images[role] = {k: asset[k] for k in ("alt", "sha256", "license", "origin")} | {
                "src": "before/" + name
            }
        previous.append(
            dict(
                number=number,
                topic=item.title,
                format=item.format,
                category=item.category,
                draft=draft,
                metrics=measurements(draft),
                images=images,
                refs=item.sources,
                edited=bool(data.get("contributor")),
                edited_by_codex=data.get("contributor") == "Codex",
                author=data.get("author"),
                model=data.get("model"),
                reviewer=data.get("reviewer"),
                reviewer_model=data.get("reviewer_model"),
            )
        )
    return previous


def readable(draft: dict, status: str) -> bytes:
    return (status + "\n\n" + "\n\n".join(reading_parts(draft)) + "\n").encode("utf-8")


def entry(
    db: Connection, cfg: Settings, item: Assignment, number: int, bundle: dict[str, bytes]
) -> dict:
    post = dict(
        number=number,
        topic=item.title,
        category=item.category,
        format=item.format,
        stage="pending",
        approved=False,
        images={},
        draft=None,
        refs=[],
        checks=[],
        briefs=[],
        author=None,
        model=None,
        reviewer=None,
        reviewer_model=None,
        metrics=None,
        local=None,
    )
    found = db.execute(
        """SELECT a.id FROM articles a JOIN topics t ON a.topic_id=t.id
                     WHERE t.slot=? AND t.title=? AND a.demo=0""",
        (item.slot, item.title),
    ).fetchone()
    if not found:
        return post
    row = article(db, found[0])
    aid = row["id"]
    refs = sources(db, row["topic_id"])
    if (
        refs != item.sources
        or row["format"] != item.format
        or db.execute("SELECT 1 FROM editorial_edits WHERE article_id=?", (aid,)).fetchone()
    ):
        raise Blocked("Для замера нужен исходный материал конвейера")
    post.update(stage=row["state"], refs=refs, briefs=[asdict(b) for b in concepts(row)])
    if not row["draft"]:
        return post
    draft = json.loads(row["draft"])
    if row["author"] not in TEXT_PROVIDERS or not valid_draft(draft):
        raise Blocked("Не установлен облачный автор")
    if row["state"] == "accepted":
        if not independent(
            row["author"], row["model"], row["reviewer"], row["reviewer_model"], False
        ):
            raise Blocked("Нет независимой проверки")
        post.update(make_entry(db, cfg, item, number, bundle))
        if any(image["origin"] != "cloudflare" for image in post["images"].values()):
            raise Blocked("В контрольный выпуск нельзя импортировать сторонние кадры")
    checks = report(db, aid)["checks"]
    post.update(
        draft=draft,
        metrics=measurements(draft),
        author=row["author"],
        model=row["model"],
        reviewer=row["reviewer"],
        reviewer_model=row["reviewer_model"],
        checks=checks,
        version=row["revisions"] + (row["state"] != "revision"),
        sha256=hashlib.sha256(row["draft"].encode()).hexdigest(),
    )
    # Незавершённый запрос рецензии не выдаём за результат проверки.
    if not checks or (checks[-1]["revision"] != row["revisions"] and row["state"] == "draft"):
        history = [
            json.loads(r["draft"]) | {"id": r["id"]}
            for r in db.execute(
                """SELECT id,draft FROM articles WHERE state='accepted' AND demo=0 AND id!=?
                   ORDER BY id DESC""",
                (aid,),
            )
        ]
        post["local"] = evaluate(draft, refs, None, history, topic=item.title, preflight=True)
    for check in checks:
        check["current"] = False
        version = db.execute(
            "SELECT reviewed_draft FROM checks WHERE article_id=? AND revision=?",
            (aid, check["revision"]),
        ).fetchone()[0]
        if version and check["revision"] + 1 != post["version"]:
            name = f"versions/{number:02}-{check['revision'] + 1}.txt"
            bundle[name] = readable(json.loads(version), "Отклонённая версия · только для разбора")
            check["file"] = name
        else:
            check["current"] = True
    bundle[f"articles/{number:02}.txt"] = readable(
        draft,
        "Текст допущен к вычитке"
        if post["approved"]
        else "Черновик без допуска · только для разбора",
    )
    return post


def build(db: Connection, cfg: Settings, previous: Path, reasons: dict[str, str]) -> Path:
    if cfg.scope != "013" or cfg.demo:
        raise Blocked("Нужна контрольная база")
    bundle: dict[str, bytes] = {}
    posts = [entry(db, cfg, item, i, bundle) for i, item in enumerate(CONTROL, 1)]
    old = baseline(previous, bundle)
    for p in posts:
        p["reason"] = reasons.get(CONTROL[p["number"] - 1].slot, "")
        if p["reason"].startswith("Текст · "):
            step = {"draft": "Независимая рецензия", "revision": "Доработка", "noted": "План"}
            p["reason"] = (
                step.get(p["stage"], "Текст") + " · " + p["reason"].removeprefix("Текст · ")
            )
        p["ready"] = p["approved"] and all(
            p["images"].get(role, {}).get("scene_ok") is True for role in ROLES
        )
    counts = dict(
        texts=sum(bool(p["draft"]) for p in posts),
        accepted=sum(p["approved"] for p in posts),
        images=sum(len(p["images"]) for p in posts),
        ready=sum(p["ready"] for p in posts),
        sources=sum(len(p["refs"]) for p in posts),
    )
    usage = usage_summary(db, scope="013")
    mock = sum(u["calls"] for u in usage if u["mock"])
    calls = sum(u["calls"] for u in usage if not u["mock"])
    if mock:
        raise Blocked("Подстановки нельзя включать в контрольный выпуск")
    totals = {
        key: sum(r["calls"] for r in usage if r["task"] in tasks)
        for key, tasks in (
            ("author", ("outline", "write", "revise")),
            ("review", ("review",)),
            ("notes", ("notes",)),
            ("images", ROLES),
            ("inspect", ("inspect",)),
            ("catalogue", ("discover",)),
        )
    }
    pairs = [
        dict(
            number=p["number"],
            category=p["category"],
            stage=p["stage"],
            before=next((v["metrics"] for v in old if v["number"] == p["number"]), None),
            after=p["metrics"],
        )
        for p in posts
    ]
    comparison = dict(
        pairs=pairs,
        baseline=[dict(number=p["number"], metrics=p["metrics"], edited=p["edited"]) for p in old],
        note="007.2 — ранее принятые версии, включая авторские правки. 013 — последний ответ конвейера, в том числе черновики без допуска. Сопоставлены первые три темы. Стилевые показатели не оценивают полезность.",
    )
    data = dict(
        status="REVIEW" if counts["ready"] == len(CONTROL) else "PARTIAL",
        counts=counts,
        calls=calls,
        calls_by_role=totals,
        requires_author_review=True,
        usage=usage,
        quotas=BudgetGuard(db, cfg).usage_window(int(time.time())),
        comparison=comparison,
        articles=posts,
    )
    outputs = {
        "report.json": data,
        "comparison.json": comparison,
        "usage.json": usage,
        "sources.json": [dict(topic=p["topic"], sources=p["refs"]) for p in posts],
    }
    outputs.update({f"articles/{p['number']:02}.json": p for p in posts})
    outputs.update({f"before/{p['number']:02}.json": p for p in old})
    for name, value in outputs.items():
        bundle[name] = json.dumps(value, ensure_ascii=False, indent=2).encode()
    env = Environment(
        loader=FileSystemLoader(Path(__file__).with_name("web") / "templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    html = env.get_template("review013.html").render(**data, old=old)
    bundle["index.html"] = html.encode()
    for name, value in bundle.items():
        if not MEMBER.fullmatch(name):
            raise Blocked("Неожиданный файл в комплекте")
        if not name.endswith(".webp"):
            public_text(cfg, value.decode("utf-8"))
    return write_bundle(cfg.home / FOLDER, FOLDER, bundle)
