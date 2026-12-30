from pathlib import Path
from sqlite3 import Connection

from .assignments import PREFIX
from .config import Settings, service_url
from .demo import SampleWriter, seed
from .providers import Router, Unavailable
from .publishing import export
from .quality import process
from .queue import AwaitingImages, Blocked
from .research import scan, take
from .visuals import files, illustrate, inspect_images, inspection_required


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
    if slot.startswith(PREFIX) or cfg.scope:
        raise Blocked("Серия обрабатывается отдельно от рабочей очереди")
    known = db.execute(
        """SELECT t.id,a.state FROM topics t LEFT JOIN articles a ON a.topic_id=t.id
        WHERE t.slot=?""",
        (slot,),
    ).fetchone()
    writer = Router(db, cfg)
    if not known or known["state"] not in ("draft", "reviewed", "accepted", "rejected"):
        if not writer.can_pair():
            raise Blocked("Нужно два бесплатных облачных провайдера")
    if not known and cfg.feeds:
        results = scan(db, cfg.feeds, cfg)
        if (
            not results.get("feeds")
            and not db.execute("SELECT 1 FROM topics WHERE state='planned'").fetchone()
        ):
            raise Unavailable("Не удалось обновить ленты")
    service_url(cfg, take(db, slot)["category"])
    aid = process(db, writer, slot, lt=cfg.languagetool, semantic=cfg.semantic)
    illustrate(db, cfg, aid)
    if len(files(db, cfg, aid)) != 2:
        raise AwaitingImages("Ожидание обеих иллюстраций", delay=3600)
    if inspection_required(db, cfg, aid) and not inspect_images(db, cfg, aid):
        raise Blocked("Проверьте соответствие иллюстраций теме")
    export(db, cfg, aid)
