"""Автономный просмотр серии и ZIP по явному перечню файлов."""

import base64
import hashlib
import json
import re
import tempfile
from pathlib import Path
from sqlite3 import Connection
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .assignments import FOLDER, SCOPE, SERIES, Assignment
from .benchmark import ranking, trials
from .config import Settings
from .editorial import encode, sources, valid_draft
from .privacy import PRIVATE
from .providers import CATALOG, TEXT_PROVIDERS, BudgetGuard, usage_summary
from .quality import evaluate, evidence_errors, example_basis, verified
from .queue import Blocked
from .visuals import files

SECRET = re.compile(
    r"(?:\bsk-(?:or-v1-)?|\bAIza|\bgsk_)[\w-]{12,}|\b[A-Za-z]:[\\/]|/Users/|/home/", re.I
)


def public_text(cfg: Settings, text: str) -> None:
    if (
        PRIVATE.search(text)
        or SECRET.search(text)
        or any(len(value) >= 8 and value in text for value in cfg.keys.values())
    ):
        raise Blocked("В выгрузке обнаружены закрытые данные")


def observations(cfg: Settings, records: list[dict]) -> dict[str, str]:
    """Литературная оценка привязана к конкретным замерам и не влияет на отбор."""
    path = cfg.home / FOLDER / "observations.json"
    if not records or not path.is_file() or path.is_symlink():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("digest") != hashlib.sha256(encode(records).encode()).hexdigest()
    ):
        return {}
    notes = data.get("notes")
    if (
        not isinstance(notes, dict)
        or not set(notes) <= {r["provider"] for r in records}
        or any(not isinstance(s, str) or not 1 <= len(s) <= 900 for s in notes.values())
    ):
        raise Blocked("Проверьте редакторские заметки к сравнению")
    public_text(cfg, encode(notes))
    return notes


def make_entry(
    db: Connection, cfg: Settings, item: Assignment, index: int, bundle: dict[str, bytes]
) -> dict[str, Any]:
    post: dict[str, Any] = dict(
        number=index,
        topic=item.title,
        category=item.category,
        format=item.format,
        refs=[],
        draft=None,
        approved=False,
        author=None,
        reviewer=None,
        stage="pending",
        images={},
        audit=None,
    )
    row = db.execute(
        """SELECT a.* FROM topics t JOIN articles a ON t.id=a.topic_id
           WHERE t.slot=? AND t.title=? AND a.demo=0""",
        (item.slot, item.title),
    ).fetchone()
    if not row:
        return post
    refs = sources(db, row["topic_id"])
    if refs != item.sources:
        raise Blocked("Изменились выдержки для ревью")
    post.update(refs=refs, stage=row["state"])
    aid = row["id"]
    if row["state"] == "accepted":
        accepted = verified(db, aid)
        if accepted["author"] not in TEXT_PROVIDERS or accepted["reviewer"] not in TEXT_PROVIDERS:
            raise Blocked("Проверьте происхождение текста")
        edit = db.execute(
            """SELECT contributor,edited_hash FROM editorial_edits
               WHERE article_id=? AND revision=?""",
            (aid, accepted["revisions"]),
        ).fetchone()
        if edit and edit["edited_hash"] != hashlib.sha256(accepted["draft"].encode()).hexdigest():
            raise Blocked("Изменился отпечаток редакторской правки")
        post.update(
            approved=True,
            author=accepted["author"],
            model=accepted["model"],
            contributor=edit["contributor"] if edit else None,
            reviewer=accepted["reviewer"],
            reviewer_model=accepted["reviewer_model"],
            reviews=accepted["revisions"] + 1,
            editions=db.execute(
                "SELECT count(*)+1 FROM rejected_editions WHERE article_id=?", (aid,)
            ).fetchone()[0],
            draft=json.loads(accepted["draft"]),
        )
        for role, (asset, path) in files(db, cfg, aid).items():
            if role not in ("cover", "detail") or path.is_symlink():
                raise Blocked("Проверьте файл иллюстрации")
            name = f"images/{index:02}-{role}.webp"
            bundle[name] = path.read_bytes()
            check = db.execute(
                "SELECT matched,artifacts FROM visual_checks WHERE digest=? AND article_hash=?",
                (asset["digest"], accepted["approved_hash"]),
            ).fetchone()
            post["images"][role] = dict(
                scene_ok=bool(check[0] and not check[1]) if check else None,
                src=name,
                alt=asset["alt"],
                origin=asset["origin"],
                license=asset["license"],
                sha256=asset["digest"],
                width=asset["width"],
                height=asset["height"],
            )
    else:
        # Внешний авторский текст можно вычитать локально. Он не становится ответом API.
        original = cfg.home / FOLDER / "originals" / (item.slot + ".json")
        if original.is_file() and not original.is_symlink():
            post.update(
                draft=json.loads(original.read_text(encoding="utf-8")), author="Авторский черновик"
            )
    draft = post["draft"]
    if draft is not None:
        if not isinstance(draft, dict) or not valid_draft(draft) or evidence_errors(draft, refs):
            raise Blocked("Нельзя включить текст без проверяемых источников")
        public_text(cfg, encode(draft))
    return post


def snapshot(
    db: Connection,
    cfg: Settings,
    bundle: dict[str, bytes],
    *,
    reasons: list[str],
    retry: str | None = None,
) -> dict[str, Any]:
    if cfg.demo:
        raise Blocked("Серия не принимает демонстрационные материалы")
    posts = [make_entry(db, cfg, item, i, bundle) for i, item in enumerate(SERIES, 1)]
    for post in posts:
        draft = post["draft"]
        if not draft:
            continue
        peers = [p["draft"] | {"id": p["number"]} for p in posts if p != post and p["draft"]]
        audit = evaluate(
            draft, post["refs"], None, peers, topic=post["topic"], semantic=cfg.semantic
        )
        post["audit"] = {
            "metrics": audit["metrics"],
            "errors": audit["errors"],
            "numbers": audit["numbers"],
            "calculations": [
                p for sec in draft["sections"] for p in sec["steps"] if example_basis(p)
            ],
            "quotes_matched": sum(q["matched"] for q in audit["evidence"]),
            "style_signals": audit["humanizer"]["features_total"],
            "style_categories": audit["humanizer"]["categories_total"],
            "archive": audit["archive"],
            "repeated_parts": audit["repeated_parts"],
        }
    all_trials = trials(db, cfg, TEXT_PROVIDERS)
    guard = BudgetGuard(db, cfg)
    records = [
        {
            k: v
            for k, v in r.items()
            if k
            in (
                "case",
                "provider",
                "route",
                "model",
                "tokens",
                "latency_ms",
                "indicators",
                "role",
                "editor_hits",
                "prompt_sha256",
                "status",
                "retry_at",
            )
        }
        for r in all_trials
    ]
    summary, _ = ranking(records)
    _, order = ranking([r for r in records if guard.enabled(r["provider"])])
    usage = usage_summary(db, scope=SCOPE)
    providers = []
    for name, spec in CATALOG.items():
        calls = [r for r in usage if r["provider"] == name and not r["mock"]]
        providers.append(
            dict(
                name=name,
                route=spec.model,
                enabled=guard.enabled(name) and (name != "cloudflare" or cfg.cf_rights),
                attempts=sum(r["calls"] for r in calls),
                catalogue=sum(r["calls"] for r in calls if r["task"] == "discover"),
                inspections=sum(r["calls"] for r in calls if r["task"] == "inspect"),
                generations=sum(r["calls"] for r in calls if r["task"] in ("cover", "detail")),
                mock=sum(r["calls"] for r in usage if r["provider"] == name and r["mock"]),
                ok=sum(r["calls"] for r in calls if r["outcome"] == "ok"),
                tokens=sum(r["tokens"] for r in calls) or None,
            )
        )
    counts = dict(
        texts=sum(bool(p["draft"]) for p in posts),
        accepted=sum(p["approved"] for p in posts),
        images=sum(len(p["images"]) for p in posts),
        sources=sum(len(p["refs"]) for p in posts),
    )
    reasons = list(reasons)
    if any(p["draft"] and not p["approved"] for p in posts):
        reasons.insert(
            0,
            "Внешние авторские черновики показаны отдельно от результатов API. Для них нет независимого допуска.",
        )
    enabled = {n for n in TEXT_PROVIDERS if guard.enabled(n)}
    if not enabled:
        reasons.append(
            "Нет подтверждённых облачных текстовых маршрутов. Сравнение ожидает настройки."
        )
    pending = enabled - {r["provider"] for r in summary if r["complete"]}
    if pending:
        reasons.append("Не завершено сравнение для " + ", ".join(sorted(pending)) + ".")
    if db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation' LIMIT 1").fetchone():
        if not any("Budget Guard" in message for message in reasons):
            reasons.append("Budget Guard остановил запросы. Проверьте стоимость и аккаунт.")
    complete = (
        counts["accepted"] == 5
        and counts["images"] == 10
        and all(p["audit"]["quotes_matched"] == len(p["refs"]) for p in posts)
        and all(img["scene_ok"] for post in posts for img in post["images"].values())
        and order
        and not retry
        and not reasons
        and not any(p["audit"]["errors"] for p in posts)
    )
    return dict(
        status="REVIEW" if complete else "PARTIAL",
        requires_author_review=True,
        counts=counts,
        providers=providers,
        usage=usage,
        benchmark=dict(
            summary=summary, records=records, order=order, notes=observations(cfg, records)
        ),
        articles=posts,
        reasons=reasons,
        retry=retry,
    )


def build(db: Connection, cfg: Settings, *, reasons: list[str], retry: str | None = None) -> Path:
    bundle: dict[str, bytes] = {}
    data = snapshot(db, cfg, bundle, reasons=reasons, retry=retry)
    folder = cfg.home / FOLDER
    folder.mkdir(exist_ok=True, parents=True)
    templates = Path(__file__).with_name("web") / "templates"
    env = Environment(
        loader=FileSystemLoader(templates),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    calculator = (templates / "minutes.js").read_text(encoding="utf-8").strip()
    digest = base64.b64encode(hashlib.sha256(calculator.encode()).digest()).decode()
    html = env.get_template("review.html").render(**data, calculator=calculator, digest=digest)
    bundle["index.html"] = html.encode("utf-8")
    outputs = {
        "report.json": data,
        "benchmark.json": data["benchmark"],
        "sources.json": [dict(topic=p["topic"], sources=p["refs"]) for p in data["articles"]],
    }
    for post in data["articles"]:
        if post["draft"]:
            outputs[f"articles/{post['number']:02}.json"] = post
    for name, value in outputs.items():
        text = json.dumps(value, ensure_ascii=False, indent=2)
        public_text(cfg, text)
        bundle[name] = text.encode("utf-8")
    public_text(cfg, html)
    return write_bundle(folder, FOLDER, bundle)


def write_bundle(folder: Path, stem: str, bundle: dict[str, bytes]) -> Path:
    """Упаковываем только созданные в памяти файлы, без обхода рабочего каталога."""
    if (
        folder.is_symlink()
        or folder.is_junction()
        or not re.fullmatch(r"review-[0-9.]+", stem)
        or any(
            not re.fullmatch(r"(?:[a-z0-9-]+/){0,2}[a-z0-9-]+[.](?:json|html|txt|webp)", name)
            for name in bundle
        )
    ):
        raise Blocked("Недопустимый путь к материалам")
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        stage = Path(temp)
        archive = stage / (stem + ".zip")
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as out:
            for name, content in bundle.items():
                out.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED)
        with ZipFile(archive) as check:
            if check.testzip() is not None or set(check.namelist()) != bundle.keys():
                raise Blocked("Ошибка сборки ZIP")
        for name, content in bundle.items():
            dest = folder / name
            if dest.is_symlink() or any(
                d.is_symlink() or d.is_junction() for d in dest.parents if d.is_relative_to(folder)
            ):
                raise Blocked("Выход за каталог отчёта")
            dest.parent.mkdir(exist_ok=True, parents=True)
            file = stage / dest.name
            file.write_bytes(content)
            file.replace(dest)
        archive.replace(folder / archive.name)
    return folder / "index.html"
