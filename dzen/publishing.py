"""Контракт статьи и адаптеров. Внешней отправки здесь нет."""

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection, Row
from tempfile import NamedTemporaryFile
from typing import Literal, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit

from .config import SERVICES, Settings, service_url
from .editorial import encode
from .quality import verified
from .queue import Blocked
from .visuals import ROLES, files, original_checked


@dataclass(frozen=True)
class Illustration:
    role: str
    path: str
    alt: str
    width: int
    height: int
    sha256: str
    origin: str
    license: str


@dataclass(frozen=True)
class Block:
    kind: Literal["heading", "paragraph", "list_item", "image", "quote", "cta"]
    text: str = ""
    url: str = ""
    role: str = ""


@dataclass(frozen=True)
class PreparedArticle:
    article_id: int
    key: str
    demo: bool
    created: int
    title: str
    description: str
    category: str
    format: str
    blocks: tuple[Block, ...]
    images: tuple[Illustration, ...]
    schema_version: int = 1
    requires_author_review: bool = True

    def json_text(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n"

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(encode(asdict(self)).encode()).hexdigest()


@dataclass(frozen=True)
class Receipt:
    external_id: str
    state: Literal["draft", "scheduled", "published", "dry_run", "local_draft", "processing"]
    url: str = ""
    published_at: int | None = None


class Publisher(Protocol):
    """Адаптер отвечает за авторский допуск, сверку ключа и подтверждение площадки."""

    def publish(
        self, article: PreparedArticle, *, media_root: Path, scheduled_at: datetime | None
    ) -> Receipt: ...


def utm(url: str, campaign: str, key: str) -> str:
    parsed = urlsplit(url)
    args = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
    ]
    args.extend(
        [
            ("utm_source", "dzen"),
            ("utm_medium", "article"),
            ("utm_campaign", campaign),
            ("utm_content", key),
        ]
    )
    return parsed._replace(query=urlencode(args)).geturl()


def assemble(db: Connection, cfg: Settings, aid: int) -> PreparedArticle:
    row = verified(db, aid)
    assets = files(db, cfg, aid)
    if row["demo"] != cfg.demo or set(assets) != set(ROLES):
        raise Blocked("Для комплекта нужны проверенные обложка и иллюстрация")
    category = row["category"]
    slug = SERVICES[category]
    key = f"{'demo-' if cfg.demo else ''}{slug}-{aid}"
    target = utm(service_url(cfg, category), slug, key)
    draft = json.loads(row["draft"])
    images = tuple(
        Illustration(
            role,
            path.relative_to(cfg.home).as_posix(),
            asset["alt"],
            asset["width"],
            asset["height"],
            asset["digest"],
            asset["origin"],
            asset["license"],
        )
        for role in ROLES
        for asset, path in [assets[role]]
    )
    return compose(row, draft, images, key, target)


def compose(
    row: Row, draft: dict, images: tuple[Illustration, ...], key: str, target: str
) -> PreparedArticle:
    """Единая раскладка неизменяемого оригинала и рабочих авторских версий."""
    # Снимки с прежней рецензией сохраняют отпечаток и точную раскладку.
    version = 2 if not row["demo"] and "owner" in json.loads(row["review"] or "{}") else 1
    detail_after = (len(draft["sections"]) + 1) // 2 if version == 2 else 2
    blocks = [Block("image", role="cover")]
    for index, section in enumerate(draft["sections"], 1):
        blocks.append(Block("heading", section["heading"]))
        for step in section["steps"]:
            blocks.append(Block("list_item" if row["format"] == "Чек-лист" else "paragraph", step))
        if index == detail_after:
            blocks.append(Block("image", role="detail"))
    blocks.extend(Block("quote", e["quote"], e["url"]) for e in draft["evidence"])
    blocks.append(Block("cta", draft["cta"], target))
    return PreparedArticle(
        row["id"],
        key,
        bool(row["demo"]),
        row["created"],
        draft["title"],
        draft["description"],
        row["category"],
        row["format"],
        tuple(blocks),
        images,
        schema_version=version,
    )


def export(db: Connection, cfg: Settings, aid: int) -> Path:
    article = assemble(db, cfg, aid)
    if not original_checked(db, cfg, aid):
        raise Blocked("Для экспорта нужна положительная проверка обеих иллюстраций")
    root = cfg.home / "articles"
    root.mkdir(exist_ok=True)
    path = root / f"{aid}.json"
    data = article.json_text()
    if path.is_file() and path.read_text(encoding="utf-8") == data:
        return path
    with NamedTemporaryFile(dir=root, delete=False) as file:
        tmp = Path(file.name)
    try:
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path
