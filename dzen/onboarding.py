"""Первый запуск без обращения к API. Форма собирает изменения до явного сохранения."""

import os
import re
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote

from dotenv import dotenv_values

from .automation.settings import control, effective, setting
from .config import SERVICES, Settings, from_env, load, service_url
from .control.setup import Credentials, credentials, save
from .db import connect
from .privacy import PRIVATE
from .providers import Router
from .queue import Blocked
from .research import public_url
from .runtime.instance import Instance, active
from .runtime.snapshots import DB, snapshot
from .setup_keys import STEPS, WORK_FIELDS, candidate, save_env


@dataclass(frozen=True)
class Account:
    fields: dict[str, str] = field(repr=False)
    confirmed: bool = False
    rights: bool = False


@dataclass(frozen=True)
class Plan:
    cfg: Settings
    changes: dict[str, str] = field(repr=False)
    telegram: Credentials | None = field(repr=False)
    warnings: tuple[str, ...]


def public_fields(cfg: Settings) -> dict[str, str]:
    return {
        "DA_CONTACT_URL": cfg.contact_url,
        "DA_FEEDS": ",".join(cfg.feeds),
        "DA_PRIMARY_DOMAINS": ",".join(cfg.primary_domains),
        "DA_DAILY": str(cfg.daily),
        "DA_MIN_INTERVAL_MINUTES": str(cfg.interval // 60),
        "DA_PUBLICATION_DAILY": str(cfg.publication_daily),
        "DA_PUBLICATION_MIN_INTERVAL_MINUTES": str(cfg.publication_interval // 60),
        "DA_AUTHOR_ROUTES": ",".join(cfg.authors),
        "DA_REVIEW_ROUTES": ",".join(cfg.reviewers),
        "DA_OLLAMA": str(int(cfg.ollama)),
        "DA_INSPECT_VISUALS": str(int(cfg.inspect_visuals)),
        "DA_FETCH_FULL": str(int(cfg.enrich)),
    }


def validate_options(root: Path, fields: dict[str, str]) -> dict[str, str]:
    if fields.keys() != WORK_FIELDS - {"DA_TELEGRAM_ENABLED"}:
        raise Blocked("Проверьте состав настроек")
    values = {k: v.strip() for k, v in fields.items()}
    for key in ("DA_FEEDS", "DA_PRIMARY_DOMAINS", "DA_AUTHOR_ROUTES", "DA_REVIEW_ROUTES"):
        values[key] = ",".join(s.strip() for s in values[key].split(",") if s.strip())
    for key in (
        "DA_DAILY",
        "DA_PUBLICATION_DAILY",
        "DA_MIN_INTERVAL_MINUTES",
        "DA_PUBLICATION_MIN_INTERVAL_MINUTES",
    ):
        if not re.fullmatch("[1-9][0-9]{0,3}", values[key]):
            raise Blocked("Проверьте дневные лимиты и интервалы в минутах")
    if any(
        values[k] not in {"0", "1"} for k in ("DA_OLLAMA", "DA_INSPECT_VISUALS", "DA_FETCH_FULL")
    ):
        raise Blocked("Проверьте настройки локальных служб")
    if any(
        PRIVATE.search(unquote(v)) or any(ord(c) < 32 or c.isspace() or c in "'\"\\<>" for c in v)
        for v in values.values()
    ):
        raise Blocked("Укажите открытые адреса без контактов, секретных параметров и пробелов")
    try:
        cfg = from_env(root, values)
    except ValueError as exc:
        raise Blocked("Проверьте интервалы, список провайдеров и подключение Ollama") from exc
    if cfg.contact_url:
        service_url(cfg, "CRM")
    if len(cfg.feeds) > 10:
        raise Blocked("Укажите не больше десяти лент")
    try:
        for feed in cfg.feeds:
            public_url(feed)
            service_url(Settings(cfg.home, contact_url=feed), "CRM")
    except (ValueError, Blocked):
        raise Blocked("Для каждой ленты укажите открытый HTTPS-адрес") from None
    if any(not re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", d) for d in cfg.primary_domains):
        raise Blocked("В приоритетных доменах укажите только имена без https:// и пути")
    values["DA_PRIMARY_DOMAINS"] = values["DA_PRIMARY_DOMAINS"].lower()
    return values


def plan(
    root: Path,
    options: dict[str, str],
    accounts: dict[str, Account],
    *,
    telegram: bool = False,
    owner: str = "",
    token: str = "",
) -> Plan:
    changes = validate_options(root, options)
    cfg = load(root=root)
    chosen = []
    for step in STEPS:
        account = accounts.get(step.name)
        if account is None:
            continue
        if not account.confirmed and not account.rights and not any(account.fields.values()):
            continue
        if not account.fields.keys() <= set(step.fields):
            raise Blocked("Неизвестный параметр аккаунта")
        fields = {k: account.fields.get(k, "") for k in step.fields}
        try:
            _, updates = candidate(cfg, step, fields, account.confirmed, account.rights)
        except Blocked as exc:
            raise Blocked(f"{step.title}. {exc}") from None
        changes.update(updates)
        chosen.append(step.name)
    if not accounts.keys() <= {step.name for step in STEPS}:
        raise Blocked("Неизвестная служба")
    changes["DA_FREE_ONLY_CONFIRMED"] = ",".join(sorted(chosen))
    changes["DA_CF_RIGHTS_CONFIRMED"] = str(int("cloudflare" in chosen))
    changes["DA_TELEGRAM_ENABLED"] = str(int(telegram))
    identity = None
    if telegram:
        if not token.strip() and not owner.strip():
            identity = credentials(root / "local/telegram.json")
        elif re.fullmatch("[1-9][0-9]{0,15}", owner.strip()):
            identity = Credentials(int(owner), token.strip())
        else:
            raise Blocked("Укажите собственный числовой User ID и токен BotFather")
    elif owner.strip() or token.strip():
        raise Blocked("Подтвердите подключение Telegram или очистите поля бота")
    if any(k in os.environ and os.environ[k] != v for k, v in changes.items()):
        raise Blocked(
            "Настройки процесса Windows перекрывают выбранные значения. Файлы не изменены"
        )
    env = {**dotenv_values(root / ".env", interpolate=False), **changes, **os.environ}
    cfg = from_env(root, env)
    warnings = []
    if not any(a != r for a in cfg.authors if a in chosen for r in cfg.reviewers if r in chosen):
        warnings.append("Для генерации нужны разные доступные автор и рецензент.")
    if not cfg.feeds:
        warnings.append("Без лент нужны заранее добавленные источники.")
    if not cfg.contact_url and not all(cfg.service_urls.get(c) for c in SERVICES):
        warnings.append("Для комплекта потребуется адрес услуги.")
    if not cfg.cf_rights:
        warnings.append("Без Workers AI потребуется ручной импорт обеих облачных иллюстраций.")
    return Plan(cfg, changes, identity, tuple(warnings))


def persist(root: Path, proposal: Plan) -> str:
    """Сначала сверяем временные файлы и снимок. Новая установка всегда на паузе."""
    cfg = proposal.cfg
    env = root / ".env"
    target = root / "local/telegram.json"
    if env.is_symlink() or target.is_symlink() or target.parent.resolve() != target.parent:
        raise Blocked("Проверьте расположение локальных настроек")
    if cfg.demo or cfg.home != load(root=root).home:
        raise Blocked("Каталог изменился. Откройте мастер заново")
    with Instance(cfg.home), TemporaryDirectory(dir=root, prefix=".env.") as staging:
        if active(cfg.home, "worker"):
            raise Blocked("Дождитесь остановки фонового шага")
        raw = env.read_bytes() if env.exists() else None
        previous = target.read_bytes() if target.exists() and proposal.telegram else None
        staged = Path(staging) / "settings"
        staged.write_bytes(raw if raw is not None else (root / ".env.example").read_bytes())
        save_env(staged, proposal.changes)
        expected = from_env(root, {**dotenv_values(staged, interpolate=False), **os.environ})
        if cfg != expected:
            raise Blocked("Настройки изменились. Проверьте параметры ещё раз")
        if proposal.telegram:
            pending = Path(staging) / "telegram"
            save(proposal.telegram, pending)
            if credentials(pending) != proposal.telegram:
                raise Blocked("Не удалось проверить сохранение Telegram")
        if (cfg.home / DB).is_file():
            snapshot(cfg.home)
        with closing(connect(cfg.home)) as db:
            if control(db)["mode"] == "running":
                setting(db, cfg, control(db)["revision"], "mode", "paused")
            if raw != (env.read_bytes() if env.exists() else None):
                raise Blocked("Локальная конфигурация изменилась")
            if proposal.telegram:
                target.parent.mkdir(exist_ok=True)
                os.replace(pending, target)
            try:
                os.replace(staged, env)
            except OSError:
                if proposal.telegram:
                    if previous is None:
                        target.unlink(missing_ok=True)
                    else:
                        pending.write_bytes(previous)
                        os.replace(pending, target)
                raise
            return str(control(db)["mode"])


def resume(cfg: Settings) -> None:
    """Отдельное действие после запуска процесса. Старые запреты оператора сохраняются."""
    if not active(cfg.home):
        raise Blocked("Сначала запустите фоновый процесс")
    with closing(connect(cfg.home)) as db:
        current = effective(db, cfg)
        if not Router(db, current).can_pair():
            raise Blocked("Проверьте разрешения автора и рецензента")
        for category in SERVICES:
            service_url(current, category)
        if (
            not current.feeds
            and not db.execute(
                "SELECT 1 FROM topics WHERE state IN ('planned','assigned')"
            ).fetchone()
        ):
            raise Blocked("Добавьте открытые источники или укажите ленты")
        setting(db, current, control(db)["revision"], "mode", "running")
