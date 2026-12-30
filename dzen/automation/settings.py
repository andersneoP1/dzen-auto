"""Настройки оператора поверх локальных разрешений. Ключей в таблицах пульта нет."""

import json
import re
from dataclasses import replace
from sqlite3 import Connection, Row
from urllib.parse import unquote, urlsplit

from ..config import SERVICES, Settings, service_url
from ..editorial import encode
from ..privacy import PRIVATE
from ..providers import CATALOG, Router
from ..queue import Blocked
from .editions import clean_input


def control(db: Connection) -> Row:
    return db.execute("SELECT * FROM control WHERE id=1").fetchone()


def effective(db: Connection, cfg: Settings) -> Settings:
    row = control(db)
    return replace(
        cfg,
        daily=row["daily"] or cfg.daily,
        interval=row["preparation_interval"] or cfg.interval,
        publication_daily=row["publication_daily"] or cfg.publication_daily,
        publication_interval=row["publication_interval"] or cfg.publication_interval,
        confirmed=cfg.confirmed.difference(json.loads(row["disabled"])),
        service_urls=cfg.service_urls | json.loads(row["links"]),
    )


def configured(cfg: Settings, name: str) -> bool:
    if cfg.demo or name not in CATALOG:
        return False
    if name == "ollama":
        return cfg.ollama
    if name == "cloudflare" and not (
        cfg.cf_rights and re.fullmatch("[0-9a-f]{32}", cfg.keys.get("account", ""))
    ):
        return False
    return name in cfg.confirmed and bool(cfg.keys.get(name, "").strip())


def preparation_warnings(db: Connection, cfg: Settings) -> list[str]:
    """Проверка локальных условий без расхода квоты. Передачу готовых версий не запрещает."""
    if cfg.demo:
        return []
    if db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation' LIMIT 1").fetchone():
        return ["Сработала блокировка расходов. Проверьте тариф и историю запросов."]
    if control(db)["mode"] == "emergency":
        return ["Действует аварийная остановка."]
    active = effective(db, cfg)
    router = Router(db, active)
    result = []
    if not router.can_pair():
        result.append("Нет разрешённой пары автора и независимого рецензента.")
    if (
        not active.feeds
        and not db.execute(
            """SELECT 1 FROM topics WHERE state='planned'
           OR (state='assigned' AND slot NOT LIKE 'task-007.2-%')"""
        ).fetchone()
    ):
        result.append("Добавьте открытые источники или настройте ленты.")
    missing = []
    for category in SERVICES:
        try:
            service_url(active, category)
        except Blocked:
            missing.append(category)
    if missing:
        result.append("Нужны адреса услуг · " + ", ".join(missing))
    if not router.guard.enabled("cloudflare"):
        result.append("Для изображений потребуется ручной импорт из облака.")
    if active.inspect_visuals and not router.guard.enabled("ollama"):
        result.append("Для сверки иллюстраций включите локальную Ollama.")
    return result


def setting(db: Connection, cfg: Settings, revision: int, key: str, value: str) -> Row:
    row = control(db)
    if row["revision"] != revision:
        raise Blocked("Настройки изменились. Обновите меню")
    if key == "mode" and value in ("running", "paused", "emergency"):
        if row["mode"] == "emergency" and value == "running":
            raise Blocked("Сначала снимите аварийную блокировку")
        if (
            value == "running"
            and db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation'").fetchone()
        ):
            raise Blocked("Проверьте расходы. Автоматический запуск заблокирован")
    elif key == "daily" and value in ("2", "3"):
        pass
    elif key == "publication_daily" and value in ("1", "2", "3"):
        pass
    elif key in ("preparation_interval", "publication_interval"):
        if not re.fullmatch(r"[1-9][0-9]{0,3}", value) or int(value) > 1440:
            raise Blocked("Введите целое число минут от 1 до 1440")
        value = str(int(value) * 60)
    elif key in ("reports", "adaptive") and value in ("0", "1"):
        pass
    elif key == "provider" and configured(cfg, value):
        disabled = set(json.loads(row["disabled"]))
        disabled.symmetric_difference_update({value})
        key, value = "disabled", encode(sorted(disabled))
    elif key in SERVICES and not cfg.demo:
        link = clean_input(value, 1000)
        if PRIVATE.search(unquote(link)) or any(c in link for c in '<>"'):
            raise Blocked("Проверьте адрес и исключите частные параметры")
        links = json.loads(row["links"])
        links[key] = link
        target = service_url(replace(cfg, service_urls=links), key)
        if any(c in (urlsplit(target).hostname or "") for c in "%_"):
            raise Blocked("Некорректное имя сайта")
        key, value = "links", encode(links)
    else:
        raise Blocked("Недоступная настройка или нет локального разрешения")
    with db:
        if not db.execute(
            f"""UPDATE control SET {key}=?, revision=revision+1
                           WHERE id=1 AND revision=?""",
            (value, revision),
        ).rowcount:
            raise Blocked("Настройки изменились")
        if key in ("daily", "preparation_interval"):
            # Пересчитать только ожидание календаря, не сдвигать сетевые паузы.
            db.execute("""UPDATE jobs SET due=coalesce(scheduled,0) WHERE kind='produce'
                         AND state='waiting' AND error='Interval'""")
        if key == "daily" and value == "2":
            # Перенесённую работу и уже взятые темы сохраняем.
            db.execute("""UPDATE jobs SET state='skipped',error='DailyReduced'
                        WHERE kind='produce' AND state IN ('ready','waiting')
                        AND attempts=0 AND unique_key GLOB '????-??-??-3'
                        AND NOT EXISTS (SELECT 1 FROM topics WHERE slot=jobs.unique_key)""")
        if key == "daily" and value == "3":
            db.execute("""UPDATE jobs SET state='ready',error=NULL
                        WHERE state='skipped' AND error='DailyReduced' AND scheduled>unixepoch()-3600""")
    return control(db)


def quota(db: Connection, cfg: Settings, now: int) -> list[dict]:
    opts = control(db)
    disabled = set(json.loads(opts["disabled"]))
    blocked = opts["mode"] == "emergency" or bool(
        db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation' LIMIT 1").fetchone()
    )
    result = []
    for name, spec in CATALOG.items():
        usage = db.execute(
            """SELECT count(*) FILTER(WHERE started>?) AS total,
         count(*) FILTER(WHERE started>?) AS minute,
         coalesce(sum(tokens) FILTER(WHERE started>?),0) tokens,
         coalesce(max(cooldown),0) AS pause FROM usage
         WHERE provider=? AND (started>? OR cooldown>?)""",
            (now - 86400, now - 60, now - 86400, name, now - 86400, now),
        ).fetchone()
        available = configured(cfg, name)
        result.append(
            dict(
                provider=name,
                model=spec.model,
                configured=available,
                enabled=available and name not in disabled and not blocked,
                daily=spec.daily,
                minute=spec.minute,
                used=usage["total"],
                left=max(0, spec.daily - usage["total"]),
                left_minute=max(0, spec.minute - usage["minute"]),
                tokens=usage["tokens"],
                pause=usage["pause"] if usage["pause"] > now else None,
            )
        )
    return result


def error(db: Connection, component: str, exc: Exception, now: int) -> None:
    """Сохраняем только класс ошибки и компонент. Не пишем тело ответа или URL."""
    kind = type(exc).__name__
    with db:
        if not db.execute(
            """UPDATE control_errors SET repeats=repeats+1,created=?
             WHERE id=(SELECT max(id) FROM control_errors)
             AND component=? AND error=? AND created>?""",
            (now, component, kind, now - 300),
        ).rowcount:
            db.execute(
                "INSERT INTO control_errors(component,error,created) VALUES(?,?,?)",
                (component, kind, now),
            )
