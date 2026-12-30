"""Локальная передача автору и строго демонстрационный Publisher."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from ..publishing import PreparedArticle, Receipt
from ..queue import Blocked
from .editions import seconds

TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).parent), autoescape=True, undefined=StrictUndefined
)


def editor_text(article: PreparedArticle) -> str:
    lines = [article.title, article.description]
    for part in article.blocks:
        if part.kind == "image":
            lines.append(f"[Вставить {part.role}.webp]")
        elif part.kind == "quote":
            if article.schema_version == 1:
                lines.append(f"«{part.text}»\n{part.url}")
        elif part.kind == "cta":
            lines.append(f"{part.text}\n{part.url}")
        elif part.kind == "list_item":
            lines.append("• " + part.text)
        else:
            lines.append(part.text)
    refs = [b.url for b in article.blocks if b.kind == "quote"]
    if refs and article.schema_version >= 2:
        lines.extend(["Источники", *refs])
    return "\n\n".join(lines) + "\n"


def materials(article: PreparedArticle, root: Path) -> dict[str, bytes]:
    if (
        len(article.title) > 140
        or "://" in article.title
        or len(editor_text(article)) > 100000
        or [i.role for i in article.images] != ["cover", "detail"]
        or [b.role for b in article.blocks if b.kind == "image"] != ["cover", "detail"]
        or any(
            urlsplit(b.url).scheme != "https" for b in article.blocks if b.kind in ("cta", "quote")
        )
    ):
        raise Blocked("Проверьте ограничения редактора и адреса")
    result = {}
    for img in article.images:
        path = (root / img.path).resolve()
        if (
            not path.is_relative_to((root / "media").resolve())
            or not path.is_file()
            or img.width < 300
            or path.stat().st_size > 30_000_000
            or len(img.alt) > 2000
        ):
            raise Blocked("Проверьте файлы и размеры изображений")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != img.sha256:
            raise Blocked("Файл изображения изменился")
        result[img.role + ".webp"] = data
    return result


def bundle(article: PreparedArticle, root: Path, *, approved: bool = False) -> Path:
    """Сборка в отдельной папке. Уже переданный или исправленный вручную каталог не затираем."""
    data = materials(article, root)
    html = TEMPLATES.get_template("transfer.html").render(
        article=article,
        images={i.role: i for i in article.images},
        stage="Согласовано для переноса" if approved else "Предпросмотр без допуска",
    )
    data["preview.html"] = html.encode()
    data["article.txt"] = editor_text(article).encode()
    manifest = json.loads(article.json_text())
    for image in manifest["images"]:
        image["path"] = image["role"] + ".webp"
    manifest["source_fingerprint"] = article.fingerprint
    manifest["local_approval"] = approved
    data["blocks.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
    folder = root / ("handoff" if approved else "proofs") / str(article.article_id)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / article.fingerprint
    if not target.exists():
        with TemporaryDirectory(dir=folder) as temp:
            staging = Path(temp) / "bundle"
            staging.mkdir()
            for name, content in data.items():
                (staging / name).write_bytes(content)
            try:
                staging.rename(target)
            except OSError:
                if not target.exists():
                    raise
    if (
        not target.is_dir()
        or target.is_symlink()
        or set(p.name for p in target.iterdir()) != data.keys()
        or any((target / k).is_symlink() or (target / k).read_bytes() != v for k, v in data.items())
    ):
        raise Blocked("Каталог передачи изменён. Сохраните его отдельно и сверьте вручную")
    return target


@dataclass
class ManualPublisher:
    """Квитанция относится только к локальному черновику для переноса."""

    approved_hash: str

    def publish(
        self, article: PreparedArticle, *, media_root: Path, scheduled_at: datetime | None
    ) -> Receipt:
        if self.approved_hash != article.fingerprint:
            raise Blocked("Нет согласования этой версии")
        bundle(article, media_root, approved=True)
        return Receipt("local:" + article.key, "draft")


@dataclass
class TestPublisher:
    """Автономная модель удалённого журнала. Запись переживает потерю ответа."""

    db: Connection
    approved_hash: str
    now: int | None = None
    __test__ = False

    def publish(
        self, article: PreparedArticle, *, media_root: Path, scheduled_at: datetime | None
    ) -> Receipt:
        if (
            not article.demo
            or self.approved_hash != article.fingerprint
            or (scheduled_at and scheduled_at.timestamp() > seconds(self.now))
        ):
            raise Blocked("Только согласованный демонстрационный выпуск по наступившему сроку")
        materials(article, media_root)
        with self.db:
            self.db.execute(
                """INSERT INTO test_receipts VALUES(?,?,?)
                ON CONFLICT(pub_key) DO NOTHING""",
                (article.key, article.fingerprint, seconds(self.now)),
            )
            return self.lookup(article)

    def lookup(self, article: PreparedArticle) -> Receipt:
        item = self.db.execute(
            "SELECT * FROM test_receipts WHERE pub_key=?", (article.key,)
        ).fetchone()
        if not article.demo or not item or item["fingerprint"] != article.fingerprint:
            raise Blocked("Нет совпадающей тестовой квитанции")
        return Receipt("test:" + article.key, "published")
