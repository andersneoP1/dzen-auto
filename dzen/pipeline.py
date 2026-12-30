from datetime import datetime
from pathlib import Path
from sqlite3 import Connection

from .config import Settings
from .demo import SampleWriter, seed
from .providers import Router, Unavailable
from .publishing import export
from .quality import process
from .queue import Blocked
from .research import scan
from .visuals import files, illustrate


def demo(db: Connection, cfg: Settings) -> Path:
    if not cfg.demo:
        raise Blocked("Выберите отдельный демонстрационный каталог")
    seed(db)
    slots = db.execute("SELECT id,slot FROM topics ORDER BY score DESC,id").fetchall()
    used = {r["slot"] for r in slots if r["slot"]}
    for i, topic in enumerate(slots, 1):
        slot = topic["slot"] or f"demo-{i}"
        while not topic["slot"] and slot in used:
            slot += "-auto"
        used.add(slot)
        aid = process(db, SampleWriter(), slot, demo=True)
        illustrate(db, cfg, aid)
        export(db, cfg, aid)
    return cfg.home / "articles"


def produce(db: Connection, cfg: Settings, slot: str) -> None:
    if cfg.demo:
        raise Blocked("Используйте demo")
    known = db.execute("SELECT 1 FROM topics WHERE slot=?", (slot,)).fetchone()
    if not known:
        if not slot.startswith(f"{datetime.now().date()}-"):
            raise Blocked("Пропущенный день")
        if cfg.feeds:
            results = scan(db, cfg.feeds)
            if (
                not results.get("feeds")
                and not db.execute("SELECT 1 FROM topics WHERE state='planned'").fetchone()
            ):
                raise Unavailable("Не удалось обновить ленты")
    writer = Router(db, cfg)
    if sum(writer.guard.enabled(n) for n in ("groq", "gemini", "openrouter")) < 2:
        raise Blocked("Нужно два бесплатных облачных провайдера")
    aid = process(db, writer, slot, lt=cfg.languagetool)
    illustrate(db, cfg, aid)
    if len(files(db, cfg, aid)) != 2:
        raise Blocked("Ожидание обеих иллюстраций")
    export(db, cfg, aid)
