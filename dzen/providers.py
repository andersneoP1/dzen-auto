"""Единственный сетевой маршрут для моделей. Квота списывается до запроса."""

import re
import time
from dataclasses import dataclass
from sqlite3 import Connection
from typing import Any, Protocol

import httpx

from .config import Settings
from .queue import Blocked


@dataclass(frozen=True)
class Endpoint:
    model: str
    url: str
    daily: int
    minute: int


CATALOG = {
    "gemini": Endpoint(
        "gemini-3.1-flash-lite",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent",
        20,
        5,
    ),
    "groq": Endpoint(
        "openai/gpt-oss-20b", "https://api.groq.com/openai/v1/chat/completions", 36, 8
    ),
    "openrouter": Endpoint(
        "openrouter/free", "https://openrouter.ai/api/v1/chat/completions", 36, 12
    ),
    "ollama": Endpoint("qwen3.5:9b-q4_K_M", "http://127.0.0.1:11434/api/chat", 80, 10),
    "cloudflare": Endpoint(
        "@cf/black-forest-labs/flux-1-schnell",
        "https://api.cloudflare.com/client/v4/accounts",
        6,
        4,
    ),
}


@dataclass(frozen=True)
class Reply:
    text: str
    provider: str
    model: str


class Writer(Protocol):
    def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply: ...


class Unavailable(Exception):
    """Можно повторить после восстановления сервиса или квоты."""


class BudgetGuard:
    def __init__(self, db: Connection, cfg: Settings):
        self.db = db
        self.cfg = cfg

    def enabled(self, name: str) -> bool:
        return (
            not self.cfg.demo
            and name in CATALOG
            and (name == "ollama" or bool(self.cfg.keys.get(name) and name in self.cfg.confirmed))
        )

    def reserve(self, name: str, task: str) -> int:
        if not self.enabled(name):
            raise Blocked("Провайдер выключен")
        spec = CATALOG[name]
        now = int(time.time())
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            day, minute, cooldown = self.db.execute(
                """SELECT count(*),coalesce(sum(started>?),0),max(cooldown)
                FROM usage WHERE provider=? AND started>?""",
                (now - 60, name, now - 86400),
            ).fetchone()
            if day >= spec.daily or minute >= spec.minute or (cooldown or 0) > now:
                raise Unavailable("Квота")
            row = self.db.execute(
                "INSERT INTO usage(provider,model,task,started) VALUES(?,?,?,?) RETURNING id",
                (name, spec.model, task, now),
            ).fetchone()
            return row[0]

    def finish(self, request: int, outcome: str, tokens: int = 0, pause: int = 0) -> None:
        with self.db:
            self.db.execute(
                "UPDATE usage SET outcome=?,tokens=?,cooldown=? WHERE id=?",
                (outcome, tokens, int(time.time()) + pause, request),
            )

    def post(
        self,
        name: str,
        task: str,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        transport: httpx.BaseTransport | None = None,
    ) -> tuple[int, dict[str, Any]]:
        spec = CATALOG.get(name)
        if not spec:
            raise Blocked("Неизвестный провайдер")
        if name == "cloudflare":
            account = self.cfg.keys.get("account", "")
            if (
                not self.cfg.cf_rights
                or not re.fullmatch("[0-9a-f]{32}", account)
                or url != f"{spec.url}/{account}/ai/run/{spec.model}"
            ):
                raise Blocked("Не подтверждён Workers AI")
        elif name == "openrouter" and (
            body.get("model") != spec.model
            or body.get("provider", {}).get("max_price")
            != {"prompt": 0, "completion": 0, "request": 0}
        ):
            raise Blocked("Для OpenRouter обязателен нулевой предел цены")
        elif url != spec.url or body.get("model", spec.model) != spec.model:
            raise Blocked("Неизвестный адрес")
        request = self.reserve(name, task)
        try:
            with httpx.Client(timeout=100, trust_env=False, transport=transport) as client:
                response = client.post(url, headers=headers, json=body)
                response.raise_for_status()
                result = response.json()
                if not isinstance(result, dict):
                    raise ValueError
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            retry = exc.response.headers.get("retry-after", "")
            seconds = int(retry) if retry.isdecimal() and len(retry) < 8 else 60
            self.finish(request, str(code), pause=max(60, seconds) if code == 429 else 0)
            raise Unavailable from None
        except (httpx.HTTPError, ValueError):
            self.finish(request, "invalid_response")
            raise Unavailable from None
        return request, result


class Router:
    def __init__(self, db: Connection, cfg: Settings, transport: httpx.BaseTransport | None = None):
        self.guard = BudgetGuard(db, cfg)
        self.transport = transport

    def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply:
        if (
            task not in {"notes", "outline", "write", "review", "revise"}
            or not 1 <= len(prompt) <= 24000
        ):
            raise Blocked("Неизвестная задача или длина запроса")
        route = ("ollama",) if task == "notes" else ("openrouter", "gemini", "groq")
        enabled = [n for n in route if n != exclude and self.guard.enabled(n)]
        if not enabled:
            raise Blocked("Нет разрешённого бесплатного провайдера для этой роли")
        for name in enabled:
            try:
                return self._call(name, task, prompt)
            except Unavailable:
                continue
        raise Unavailable("Квота или ошибка сервиса")

    def _call(self, name: str, task: str, prompt: str) -> Reply:
        spec = CATALOG[name]
        key = self.guard.cfg.keys.get(name, "")
        headers = {}
        body: dict[str, Any] = {
            "model": spec.model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if name == "gemini":
            headers = {"x-goog-api-key": key}
            body = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "maxOutputTokens": 4096,
                    "responseMimeType": "application/json",
                },
            }
        elif name == "ollama":
            body.update(stream=False, think=False, options={"num_ctx": 4096, "num_predict": 350})
        else:
            headers = {"Authorization": "Bearer " + key}
            body["max_completion_tokens" if name == "groq" else "max_tokens"] = 4096
            if name == "openrouter":
                body["provider"] = {
                    "max_price": {"prompt": 0, "completion": 0, "request": 0},
                    "allow_fallbacks": False,
                }
        req, out = self.guard.post(name, task, spec.url, headers, body, self.transport)
        try:
            if name == "gemini":
                content = out["candidates"][0]["content"]["parts"][-1]["text"]
                tokens = out.get("usageMetadata", {}).get("totalTokenCount", 0)
            elif name == "ollama":
                content = out["message"]["content"]
                tokens = out.get("prompt_eval_count", 0) + out.get("eval_count", 0)
            else:
                content = out["choices"][0]["message"]["content"]
                tokens = out.get("usage", {}).get("total_tokens", 0)
            if not isinstance(content, str) or not content.strip() or not isinstance(tokens, int):
                raise ValueError
        except (IndexError, KeyError, AttributeError, TypeError, ValueError):
            self.guard.finish(req, "invalid_schema")
            raise Unavailable from None
        self.guard.finish(req, "ok", tokens)
        return Reply(content.strip(), name, out.get("model") or spec.model)
