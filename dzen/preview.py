"""Необязательный локальный просмотр комплекта, без размещения в сети."""

import hashlib
import json
import math
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection
from typing import Any
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .config import Settings
from .publishing import assemble
from .queue import MOSCOW, Blocked
from .visuals import original_checked

WEB = Path(__file__).with_name("web")
BRAND = "Dzen Auto"
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
Post = dict[str, Any]


def posts(db: Connection, cfg: Settings, folder: Path) -> list[Post]:
    output = []
    order = "a.id" if cfg.demo else "a.created DESC,a.id DESC"
    ids = db.execute(
        f"""SELECT a.id FROM articles a WHERE state='accepted' AND demo=?
        AND (SELECT count(*) FROM assets WHERE article_id=a.id)=2 ORDER BY {order}""",
        (cfg.demo,),
    ).fetchall()
    for (aid,) in ids:
        if not original_checked(db, cfg, aid):
            continue
        article = assemble(db, cfg, aid)
        slug = article.key
        dt = datetime.fromtimestamp(article.created, MOSCOW)
        post: Post = dict(
            title=article.title,
            description=article.description,
            slug=slug,
            href=slug + ".html",
            category=article.category,
            format=article.format,
            iso=dt.isoformat(),
            date=f"{dt.day} {MONTHS[dt.month - 1]} {dt.year}",
            minutes=max(1, math.ceil(sum(len(b.text.split()) for b in article.blocks) / 180)),
            sections=[],
            evidence=[],
        )
        for image in article.images:
            dest = f"assets/{slug}-{image.role}.webp"
            shutil.copyfile(cfg.home / image.path, folder / dest)
            post[image.role] = dict(src=dest, alt=image.alt, width=image.width, height=image.height)
        checklist = [article.title, "", article.description]
        for block in article.blocks:
            if block.kind == "heading":
                post["sections"].append(dict(heading=block.text, steps=[], detail=False))
                checklist.extend(["", block.text])
            elif block.kind in ("paragraph", "list_item"):
                post["sections"][-1]["steps"].append(block.text)
                checklist.append(("[ ] " if block.kind == "list_item" else "\n") + block.text)
            elif block.kind == "image" and block.role == "detail":
                post["sections"][-1]["detail"] = True
            elif block.kind == "quote":
                post["evidence"].append(
                    dict(quote=block.text, url=block.url, host=urlsplit(block.url).hostname)
                )
            elif block.kind == "cta":
                post.update(cta=block.text, contact=block.url)
                checklist.extend(
                    [
                        "",
                        block.text,
                        block.url,
                        "",
                        "Источники",
                        *(r["url"] for r in post["evidence"]),
                    ]
                )
        (folder / f"{slug}.txt").write_text("\n".join(checklist), encoding="utf-8-sig")
        output.append(post)
    if not output:
        raise Blocked("Нет статей с допуском и обеими иллюстрациями")
    return output


def render(db: Connection, cfg: Settings, folder: Path) -> None:
    shutil.copytree(WEB / "static", folder / "assets")
    items = posts(db, cfg, folder)
    env = Environment(
        loader=FileSystemLoader(WEB / "templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals.update(
        items=items,
        demo=cfg.demo,
        brand=BRAND,
        categories=list(dict.fromkeys(p["category"] for p in items)),
    )
    for current in [None, *items]:
        title = (current["title"] + " — " if current else "") + BRAND + " · Локальный просмотр"
        related = [p for p in items if p != current][:2]
        name = current["href"] if current else "index.html"
        template = env.get_template("article.html" if current else "index.html")
        (folder / name).write_text(
            template.render(
                post=current,
                title=title,
                related=related,
            ),
            encoding="utf-8",
        )


def inventory(folder: Path) -> dict[str, str]:
    listing = {}
    for path in folder.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise Blocked("Ссылка внутри каталога сборки")
        if path.is_file():
            listing[path.relative_to(folder).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return listing


def owned(cfg: Settings) -> Path:
    folder = cfg.home / "preview"
    marker = cfg.home / "preview-manifest.json"
    if (
        folder.is_symlink()
        or folder.is_junction()
        or not folder.is_dir()
        or not marker.is_file()
        or inventory(folder) != json.loads(marker.read_text(encoding="utf-8"))
    ):
        raise Blocked("Каталог предпросмотра чужой или изменён. Сохраните его отдельно")
    return folder


def build(db: Connection, cfg: Settings) -> Path:
    site = cfg.home / "preview"
    marker = cfg.home / "preview-manifest.json"
    if site.exists() or site.is_symlink():
        owned(cfg)
    token = uuid.uuid4().hex
    temp = cfg.home / ("build-" + token)
    old = cfg.home / ("old-" + token)
    manifest = cfg.home / ("manifest-" + token + ".json")
    temp.mkdir()
    try:
        render(db, cfg, temp)
        manifest.write_text(json.dumps(inventory(temp), sort_keys=True), encoding="utf-8")
        if site.exists():
            owned(cfg).rename(old)
        try:
            temp.rename(site)
            manifest.replace(marker)
        except OSError:
            if site.exists() and not temp.exists():
                site.rename(temp)
            if old.exists():
                old.rename(site)
            raise
        if old.exists():
            shutil.rmtree(old)
    finally:
        if temp.exists():
            shutil.rmtree(temp)
        manifest.unlink(missing_ok=True)
    return site
