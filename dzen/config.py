import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Settings:
    home: Path
    daily: int = 2
    base_url: str = "http://127.0.0.1:8765"
    contact_url: str = ""
    feeds: tuple[str, ...] = ()
    confirmed: frozenset[str] = frozenset()
    keys: dict[str, str] = field(default_factory=dict, repr=False)
    demo: bool = False
    languagetool: bool = False
    cf_rights: bool = False


def load(demo: bool = False) -> Settings:
    """Демонстрация не читает ключей и не разделяет состояния с рабочим запуском."""
    if demo:
        return Settings(ROOT / "var" / "demo", demo=True)
    env = {**dotenv_values(ROOT / ".env", interpolate=False), **os.environ}

    def value(key: str, default: str = "") -> str:
        return (env.get(key) or default).strip()

    def items(key: str) -> tuple[str, ...]:
        return tuple(v.strip() for v in value(key).split(",") if v.strip())

    home = (ROOT / value("DA_HOME", "var")).resolve()
    daily = int(value("DA_DAILY", "2"))
    if not home.is_relative_to(ROOT / "var") or daily not in (2, 3):
        raise ValueError("DA_HOME или DA_DAILY")
    base = value("DA_BASE_URL", "http://127.0.0.1:8765").rstrip("/")
    contact = value("DA_CONTACT_URL")
    url = urlsplit(base)
    if (
        (url.scheme != "https" and base != "http://127.0.0.1:8765")
        or not url.hostname
        or url.username
        or url.query
        or url.fragment
    ):
        raise ValueError("DA_BASE_URL")
    if contact and (
        urlsplit(contact).scheme != "https"
        or not urlsplit(contact).hostname
        or urlsplit(contact).username
    ):
        raise ValueError("DA_CONTACT_URL")
    return Settings(
        home / "live",
        daily,
        base,
        contact,
        items("DA_FEEDS"),
        frozenset(items("DA_FREE_ONLY_CONFIRMED")),
        {name: value(name.upper() + "_API_KEY") for name in ("openrouter", "groq", "gemini")}
        | {"cloudflare": value("CF_API_TOKEN"), "account": value("CF_ACCOUNT_ID")},
        languagetool=value("DA_LANGUAGETOOL") == "1",
        cf_rights=value("DA_CF_RIGHTS_CONFIRMED") == "1",
    )
