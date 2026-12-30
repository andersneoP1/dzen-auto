"""Статическая сборка с проверенным набором файлов. Сетевой публикации нет."""

import hashlib
import json
import math
import shutil
import uuid
import zipfile
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from sqlite3 import Connection
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .config import Settings
from .quality import prose, verified
from .queue import Blocked
from .visuals import ROLES, files

WEB = Path(__file__).with_name("web")
BRAND = "Dzen Auto"
SUMMARY = "Журнал об автоматизации бизнеса. Практические инструкции по настройке CRM, онлайн-записи и интеграций для предпринимателей."
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
SLUGS = {
    "CRM": "crm",
    "Онлайн-запись": "booking",
    "Интеграции": "integration",
    "Процессы": "process",
}
Post = dict[str, Any]


def utm(url: str, medium: str, slug: str) -> str:
    u = urlsplit(url)
    args = [
        (k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not k.startswith("utm_")
    ]
    return urlunsplit(
        u._replace(
            query=urlencode(
                args + [("utm_source", "dzen_auto"), ("utm_medium", medium), ("utm_campaign", slug)]
            )
        )
    )


def posts(db: Connection, cfg: Settings, folder: Path) -> list[Post]:
    output = []
    order = "a.id" if cfg.demo else "a.created DESC,a.id DESC"
    ids = db.execute(
        f"""SELECT a.id FROM articles a WHERE state='accepted' AND demo=?
        ORDER BY {order}""",
        (cfg.demo,),
    ).fetchall()
    for (aid,) in ids:
        row = verified(db, aid)
        assets = files(db, cfg, aid)
        if set(assets) != set(ROLES):
            continue
        post = json.loads(row["draft"])
        slug = f"{SLUGS[row['category']]}-{aid}"
        dt = datetime.fromtimestamp(row["created"], UTC)
        post.update(
            slug=slug,
            href=slug + ".html",
            url=cfg.base_url + "/" + slug + ".html",
            category=row["category"],
            format=row["format"],
            iso=dt.isoformat(),
            date=f"{dt.day} {MONTHS[dt.month - 1]} {dt.year}",
            rss_date=format_datetime(dt, usegmt=True),
            minutes=max(1, math.ceil(len(" ".join(prose(post)).split()) / 180)),
            contact=utm(cfg.contact_url, "article", slug) if cfg.contact_url else "",
        )
        for role, (asset, path) in assets.items():
            dest = f"assets/{slug}-{role}.webp"
            shutil.copyfile(path, folder / dest)
            post[role] = {
                "src": dest,
                "alt": asset["alt"],
                "width": asset["width"],
                "height": asset["height"],
            }
        for ref in post["evidence"]:
            ref["host"] = urlsplit(ref["url"]).hostname
        checklist = [post["title"], ""]
        for sec in post["sections"]:
            checklist.extend([sec["heading"], *("[ ] " + step for step in sec["steps"]), ""])
        checklist.append(post["url"])
        (folder / f"{slug}.txt").write_text("\n".join(checklist), encoding="utf-8-sig")
        output.append(post)
    if not output:
        raise Blocked("Нет статей с допуском и обеими иллюстрациями")
    return output


def feeds(folder: Path, items: list[Post], cfg: Settings, local: bool) -> None:
    sitemap = ET.Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    for tag, val in {
        "title": BRAND,
        "link": cfg.base_url + "/",
        "description": SUMMARY,
        "language": "ru",
    }.items():
        ET.SubElement(channel, tag).text = val
    ET.SubElement(ET.SubElement(sitemap, "url"), "loc").text = cfg.base_url + "/"
    for i, post in enumerate(items):
        link = ET.SubElement(sitemap, "url")
        ET.SubElement(link, "loc").text = post["url"]
        ET.SubElement(link, "lastmod").text = post["iso"][:10]
        if i >= 50:
            continue
        item = ET.SubElement(channel, "item")
        for key, val in {
            "title": post["title"],
            "description": post["description"],
            "category": post["category"],
            "link": utm(post["url"], "rss", post["slug"]),
            "guid": post["url"],
            "pubDate": post["rss_date"],
        }.items():
            ET.SubElement(item, key).text = val
        cover = post["cover"]["src"]
        ET.SubElement(
            item,
            "enclosure",
            url=cfg.base_url + "/" + cover,
            type="image/webp",
            length=str((folder / cover).stat().st_size),
        )
    for root, name in ((sitemap, "sitemap.xml"), (rss, "rss.xml")):
        ET.indent(root)
        ET.ElementTree(root).write(folder / name, encoding="utf-8", xml_declaration=True)
    instruction = "Disallow: /" if local else "Allow: /"
    (folder / "robots.txt").write_text(
        f"User-agent: *\n{instruction}\nSitemap: {cfg.base_url}/sitemap.xml\n", encoding="utf-8"
    )


def render(db: Connection, cfg: Settings, folder: Path) -> None:
    shutil.copytree(WEB / "static", folder / "assets")
    items = posts(db, cfg, folder)
    local = cfg.demo or cfg.base_url.startswith("http://")
    env = Environment(
        loader=FileSystemLoader(WEB / "templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals.update(
        base=cfg.base_url,
        items=items,
        local=local,
        demo=cfg.demo,
        brand=BRAND,
        categories=list(dict.fromkeys(p["category"] for p in items)),
    )
    for current in [None, *items]:
        url = current["url"] if current else cfg.base_url + "/"
        title = (
            current["title"] + " — " + BRAND
            if current
            else BRAND + " — журнал об автоматизации бизнеса"
        )
        description = current["description"] if current else SUMMARY
        image = cfg.base_url + "/" + (current or items[0])["cover"]["src"]
        schema = {
            "@context": "https://schema.org",
            "@type": "BlogPosting" if current else "Blog",
            "url": url,
            "name": title,
            "description": description,
            "image": image,
            "inLanguage": "ru",
        }
        related = []
        if current:
            schema.update(
                headline=current["title"],
                datePublished=current["iso"],
                articleSection=current["category"],
                mainEntityOfPage=url,
                citation=[s["url"] for s in current["evidence"]],
            )
            related = sorted(
                (p for p in items if p != current),
                key=lambda p: p["category"] != current["category"],
            )[:2]
        else:
            schema["blogPost"] = [
                {"@type": "BlogPosting", "url": p["url"], "headline": p["title"]} for p in items
            ]
        name = current["href"] if current else "index.html"
        template = env.get_template("article.html" if current else "index.html")
        (folder / name).write_text(
            template.render(
                post=current,
                title=title,
                description=description,
                canonical=url,
                og_image=image,
                schema=schema,
                related=related,
            ),
            encoding="utf-8",
        )
    feeds(folder, items, cfg, local)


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
    folder = cfg.home / "site"
    marker = cfg.home / "site-manifest.json"
    if (
        folder.is_symlink()
        or folder.is_junction()
        or not folder.is_dir()
        or not marker.is_file()
        or inventory(folder) != json.loads(marker.read_text(encoding="utf-8"))
    ):
        raise Blocked("Каталог сайта чужой или изменён. Сохраните его отдельно")
    return folder


def build(db: Connection, cfg: Settings) -> Path:
    site = cfg.home / "site"
    marker = cfg.home / "site-manifest.json"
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


def pages(db: Connection, cfg: Settings) -> Path:
    """Формат Cloudflare Pages Direct Upload (панель). Только локальный архив."""
    site = build(db, cfg)
    paths = inventory(site)
    if len(paths) > 1000 or any((site / p).stat().st_size > 25 * 1024 * 1024 for p in paths):
        raise Blocked("Превышены ограничения Direct Upload")
    output = cfg.home / (
        "pages-preview.zip" if cfg.demo or cfg.base_url.startswith("http://") else "pages.zip"
    )
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for name in sorted(paths):
            bundle.write(site / name, name)
    return output
