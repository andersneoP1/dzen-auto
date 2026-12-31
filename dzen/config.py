import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

from .privacy import PRIVATE
from .queue import MIN_INTERVAL, Blocked

ROOT = Path(__file__).resolve().parents[1]
TEXT_PROVIDERS = ("openrouter", "gemini", "groq")
AUTHORS = ("gemini", "groq")
REVIEWERS = ("openrouter", "groq")


def valid_routes(routes: tuple[str, ...]) -> bool:
    return len(set(routes)) == len(routes) and set(routes) <= set(TEXT_PROVIDERS)


@dataclass(frozen=True)
class Settings:
    home: Path
    daily: int = 2
    interval: int = MIN_INTERVAL
    contact_url: str = ""
    feeds: tuple[str, ...] = ()
    confirmed: frozenset[str] = frozenset()
    keys: dict[str, str] = field(default_factory=dict, repr=False)
    demo: bool = False
    languagetool: bool = False
    cf_rights: bool = False
    semantic: bool = False
    primary_domains: tuple[str, ...] = ()
    enrich: bool = False
    service_urls: dict[str, str] = field(default_factory=dict)
    scope: str = ""
    authors: tuple[str, ...] = AUTHORS
    reviewers: tuple[str, ...] = REVIEWERS
    ollama: bool = True
    inspect_visuals: bool = False
    telegram_enabled: bool = True
    publication_daily: int = 2
    publication_interval: int = MIN_INTERVAL
    quota_history: Path | None = None
    dzen_publish_enabled: bool = False
    dzen_channel_id: str = ""
    dzen_headless: bool = False
    dzen_selectors: Path | None = None

    def __post_init__(self) -> None:
        if self.inspect_visuals and not self.ollama:
            raise ValueError("DA_INSPECT_VISUALS требует DA_OLLAMA")
        if self.publication_daily not in (1, 2, 3) or not 60 <= self.publication_interval <= 86400:
            raise ValueError("DA_PUBLICATION_DAILY или DA_PUBLICATION_MIN_INTERVAL_MINUTES")
        if not all(routes and valid_routes(routes) for routes in (self.authors, self.reviewers)):
            raise ValueError("DA_AUTHOR_ROUTES или DA_REVIEW_ROUTES")


SERVICES = {
    "CRM": "crm",
    "Онлайн-запись": "booking",
    "Интеграции": "integration",
    "Процессы": "process",
}


def service_url(cfg: Settings, category: str) -> str:
    slug = SERVICES[category]
    if cfg.demo:
        return "https://example.org/" + slug
    url = cfg.service_urls.get(category) or cfg.contact_url
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port not in (443, None):
            raise Blocked("Для HTTPS используйте стандартный порт")
    except ValueError:
        raise Blocked("Некорректный адрес услуги") from None
    try:
        public = ipaddress.ip_address(host).is_global
    except ValueError:
        public = not host.endswith((".local", ".internal", ".localhost"))
    if (
        not public
        or parts.scheme != "https"
        or not parts.hostname
        or "." not in parts.hostname
        or parts.username is not None
        or PRIVATE.search(url)
        or "\\" in url
        or any(c.isspace() for c in url)
    ):
        raise Blocked("Укажите открытый HTTPS-адрес услуги или DA_CONTACT_URL")
    return url


def load(demo: bool = False, *, root: Path | None = None) -> Settings:
    """Демонстрация не читает ключей и не разделяет состояния с рабочим запуском."""
    root = (root or ROOT).resolve()
    if demo:
        return Settings(root / "var" / "demo", demo=True, telegram_enabled=False)
    return from_env(root, {**dotenv_values(root / ".env", interpolate=False), **os.environ})


def from_env(root: Path, env: dict[str, str | None]) -> Settings:
    """Общий разбор .env и ещё не сохранённого ввода мастера."""

    def value(key: str, default: str = "") -> str:
        return (env.get(key) or default).strip()

    def items(key: str) -> tuple[str, ...]:
        return tuple(v.strip() for v in value(key).split(",") if v.strip())

    home = (root / value("DA_HOME", "var")).resolve()
    daily = int(value("DA_DAILY", "2"))
    minutes = int(value("DA_MIN_INTERVAL_MINUTES", "180"))
    if not 1 <= minutes <= 1440:
        raise ValueError("DA_MIN_INTERVAL_MINUTES")
    if not home.is_relative_to(root / "var") or daily not in (2, 3):
        raise ValueError("DA_HOME или DA_DAILY")
    return Settings(
        home / "live",
        daily,
        minutes * 60,
        value("DA_CONTACT_URL"),
        items("DA_FEEDS"),
        frozenset(items("DA_FREE_ONLY_CONFIRMED")),
        {name: value(name.upper() + "_API_KEY") for name in ("openrouter", "groq", "gemini")}
        | {"cloudflare": value("CF_API_TOKEN"), "account": value("CF_ACCOUNT_ID")},
        languagetool=value("DA_LANGUAGETOOL") == "1",
        semantic=value("DA_SEMANTIC") == "1",
        primary_domains=items("DA_PRIMARY_DOMAINS"),
        enrich=value("DA_FETCH_FULL") == "1",
        service_urls={c: value(f"DA_{slug.upper()}_URL") for c, slug in SERVICES.items()},
        cf_rights=value("DA_CF_RIGHTS_CONFIRMED") == "1",
        authors=items("DA_AUTHOR_ROUTES") if "DA_AUTHOR_ROUTES" in env else AUTHORS,
        reviewers=items("DA_REVIEW_ROUTES") if "DA_REVIEW_ROUTES" in env else REVIEWERS,
        ollama=value("DA_OLLAMA", "1") == "1",
        inspect_visuals=value("DA_INSPECT_VISUALS") == "1",
        telegram_enabled=value("DA_TELEGRAM_ENABLED", "1") == "1",
        publication_daily=int(value("DA_PUBLICATION_DAILY", "2")),
        publication_interval=int(value("DA_PUBLICATION_MIN_INTERVAL_MINUTES", "180")) * 60,
        dzen_publish_enabled=value("DA_DZEN_PUBLISH_ENABLED") == "1",
        dzen_channel_id=value("DA_DZEN_CHANNEL_ID"),
        dzen_headless=value("DA_DZEN_HEADLESS") == "1",
        dzen_selectors=(root / value("DA_DZEN_SELECTORS")).resolve()
        if value("DA_DZEN_SELECTORS")
        else None,
    )
