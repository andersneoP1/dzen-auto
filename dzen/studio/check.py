"""Автономное испытание на принятом оригинале. Исходная БД открывается только для чтения."""

import json
from contextlib import closing
from pathlib import Path

from ..automation.editions import clean_review
from ..config import ROOT, SERVICES, Settings
from ..editorial import article
from ..providers import independent
from ..publishing import assemble
from ..queue import Blocked
from ..runtime.snapshots import readonly
from ..visuals import original_checked
from .publisher import DzenPublisher, Mode, draft_folder


def check_original(home: Path, aid: int, *, demo: bool, screenshots: bool) -> dict:
    home = home.resolve()
    # Ни миграций старых баз, ни чтения .env. Тестовый домен никогда не идёт в рабочую очередь.
    with closing(readonly(home / "editor.sqlite3")) as db:
        row = article(db, aid)
        if not (
            bool(row["demo"]) == demo
            and clean_review(json.loads(row["review"] or "{}"))
            and independent(
                row["author"], row["model"], row["reviewer"], row["reviewer_model"], demo
            )
        ):
            raise Blocked("Для проверки нужен принятый оригинал с независимой рецензией")
        cfg = Settings(
            home, demo=demo, contact_url="https://example.org/" + SERVICES[row["category"]]
        )
        prepared = assemble(db, cfg, aid)
        if not original_checked(db, cfg, aid):
            raise Blocked("Проверьте соответствие иллюстраций исходному тексту")
    output = ROOT / "var" / "studio-checks"
    publisher = DzenPublisher(
        mode=Mode.DRAFT, local_editor=True, output_root=output, screenshots=screenshots
    )
    folder = draft_folder(output, prepared)
    exists = folder.exists()
    receipt = publisher.publish(prepared, media_root=home, scheduled_at=None)
    return {
        "state": receipt.state,
        "already_saved": exists,
        "demo": demo,
        "external_changes": False,
        "sample_destination": "example.org",
        "blocks": len(prepared.blocks),
        "images": len(prepared.images),
        "links": sum(bool(b.url) for b in prepared.blocks),
        "preview": str(folder / "preview.html"),
        "screenshots": str(output / "studio-shots" / prepared.key / prepared.fingerprint)
        if screenshots
        else None,
    }
