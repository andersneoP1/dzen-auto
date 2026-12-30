"""Единственный сетевой маршрут для моделей. Квота списывается до запроса."""

import base64
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from sqlite3 import Connection
from typing import Any, Protocol

import httpx

from .automation.free import MAX_PROMPT, contains_key, cost_alarm, request_matches
from .config import TEXT_PROVIDERS, Settings, valid_routes
from .privacy import PRIVATE
from .queue import Blocked, Deferred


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
    tokens: int | None = None
    reported_model: str | None = None


class Writer(Protocol):
    def ask(self, task: str, prompt: str, *, exclude: str = "") -> Reply: ...


class Unavailable(Deferred):
    """Можно повторить после восстановления сервиса или квоты."""


class RouteRejected(Blocked):
    """Конкретный маршрут недоступен. Политика безопасности и цены не меняется."""


class InvalidReply(Unavailable):
    """Ошибочный формат генерации допускает только ограниченные повторы."""

    wait = False
    reason = "contract"


TASKS = {"outline", "write", "review", "revise", "probe"}
# Выпуск из пяти материалов. При 1024×1024 и четырёх шагах FLUX.1 schnell
# расчёт для 16 кадров составляет 921,6 нейрона из 10 000 на Workers Free.
SERIES_CF_ATTEMPTS = 16
STRUCTURED_TOKENS = 8192
INSPECTION_SCHEMA = {
    "type": "object",
    "properties": {"matched": {"type": "boolean"}, "artifacts": {"type": "boolean"}},
    "required": ["matched", "artifacts"],
    "additionalProperties": False,
}
REVIEW_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "editorial_review",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "unsupported": {"type": "array", "items": {"type": "string"}},
                "issues": {"type": "array", "items": {"type": "string"}},
                "judgments": {"type": "array", "items": {"type": "integer"}},
                "owner": {
                    "type": "object",
                    "properties": {k: {"type": "string"} for k in ("decision", "stakes", "limit")},
                    "required": ["decision", "stakes", "limit"],
                    "additionalProperties": False,
                },
                "approved": {"type": "boolean"},
            },
            "required": ["unsupported", "issues", "judgments", "owner", "approved"],
            "additionalProperties": False,
        },
    },
}


def schema_object(fields: dict) -> dict:
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


DRAFT_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "editorial_draft",
        "strict": True,
        "schema": schema_object(
            {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "sections": {
                    "type": "array",
                    "items": schema_object(
                        {
                            "heading": {"type": "string"},
                            "steps": {"type": "array", "items": {"type": "string"}},
                        }
                    ),
                },
                "cta": {"type": "string"},
                "evidence": {
                    "type": "array",
                    "items": schema_object(
                        {
                            "url": {"type": "string"},
                            "quote": {"type": "string"},
                        }
                    ),
                },
            }
        ),
    },
}


def free_route() -> dict[str, Any]:
    return {"max_price": {"prompt": 0, "completion": 0, "request": 0}, "allow_fallbacks": False}


def retry_delay(header: str, now: int) -> int:
    if header.isdecimal() and len(header) < 10:
        return max(60, int(header))
    try:
        retry = parsedate_to_datetime(header)
        if retry.tzinfo:
            return max(60, int(retry.timestamp()) - now)
    except (ValueError, TypeError, OverflowError):
        pass
    return 300


def allowed(name: str, task: str, body: dict[str, Any]) -> bool:
    """Закрытый перечень параметров исключает дополнительные модели и платные инструменты."""
    if name == "cloudflare":
        return (
            task in ("cover", "detail")
            and set(body) == {"prompt", "steps"}
            and body["steps"] == 4
            and isinstance(body["prompt"], str)
            and 1 <= len(body["prompt"]) <= 2048
            and not PRIVATE.search(body["prompt"])
        )
    if name == "ollama":
        fields = {"model", "messages", "stream", "think", "options"}
        if task == "inspect":
            fields.add("format")
            if body.get("format") != INSPECTION_SCHEMA:
                return False
        return (
            task in ("notes", "inspect")
            and set(body) == fields
            and body["model"] == CATALOG[name].model
            and body["stream"] is False
            and body["think"] is False
            and body["options"] == {"num_ctx": 4096, "num_predict": 350}
            and isinstance(body["messages"], list)
            and len(body["messages"]) == 1
            and isinstance(body["messages"][0], dict)
            and set(body["messages"][0])
            == ({"role", "content", "images"} if task == "inspect" else {"role", "content"})
        )
    if task not in TASKS:
        return False
    if name == "gemini":
        return set(body) == {"contents", "generationConfig"} and body["generationConfig"] == {
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
        }
    if body.get("model") != CATALOG[name].model:
        return False
    if name == "openrouter":
        fields = {"model", "messages", "max_tokens", "provider"}
        if "response_format" in body:
            if (
                task not in ("write", "revise", "review")
                or body["response_format"] != (REVIEW_FORMAT if task == "review" else DRAFT_FORMAT)
                or body.get("reasoning") != {"effort": "low"}
            ):
                return False
            fields.update(("response_format", "reasoning"))
        return (
            set(body) == fields
            and body["provider"] == free_route()
            and body["max_tokens"] == (STRUCTURED_TOKENS if "response_format" in body else 4096)
        )
    fields = {"model", "messages", "max_completion_tokens"}
    if "response_format" in body:
        formats = [{"type": "json_object"}]
        if task in ("write", "revise", "review"):
            formats.append(REVIEW_FORMAT if task == "review" else DRAFT_FORMAT)
        if (
            task == "probe"
            or body["response_format"] not in formats
            or body.get("reasoning_effort") != "low"
        ):
            return False
        fields.update(("response_format", "reasoning_effort"))
    return name == "groq" and set(body) == fields and body["max_completion_tokens"] == 4096


def named_model(name: str | None) -> str:
    """У бесплатного агрегатора может быть известно только имя маршрута."""
    model = (name or "").strip().casefold().removesuffix(":free").split("/")[-1]
    return "" if model in {"free", "auto", "unknown"} else model


def independent(author: str, model: str, reviewer: str, other: str, demo: bool) -> bool:
    if not (author and reviewer and model and other) or author.casefold() == reviewer.casefold():
        return False
    if demo:
        return True
    return (
        author in TEXT_PROVIDERS
        and reviewer in TEXT_PROVIDERS
        and bool(named_model(model))
        and bool(named_model(other))
        and named_model(model) != named_model(other)
    )


def purpose(task: str, benchmark: bool) -> str:
    if benchmark:
        return "benchmark"
    if task in ("discover", "inspect", "notes", "probe"):
        return task
    return "image" if task in ("cover", "detail") else "editorial"


def usage_summary(
    db: Connection, *, start: int = 0, end: int = 2**63 - 1, scope: str | None = None
) -> list[dict[str, Any]]:
    """В журнале старых версий нет сведений о подстановке и части задач сравнения."""
    return [
        dict(row)
        for row in db.execute(
            """SELECT provider,model,reported_model,scope,purpose,mock,task,outcome,reason,
                      count(*) AS calls,sum(tokens) AS tokens
               FROM usage WHERE started>=? AND started<? AND (? IS NULL OR scope=?)
               GROUP BY provider,model,reported_model,scope,purpose,mock,task,outcome,reason
               ORDER BY provider,task,scope,purpose,model,reported_model,outcome,reason,mock""",
            (start, end, scope, scope),
        )
    ]


class BudgetGuard:
    def __init__(self, db: Connection, cfg: Settings, *, benchmark: bool = False):
        self.benchmark = benchmark
        self.db = db
        self.cfg = cfg

    def enabled(self, name: str) -> bool:
        if self.cfg.demo or name not in CATALOG:
            return False
        if self.db.execute(
            """SELECT 1 FROM control WHERE mode='emergency'
               OR EXISTS (SELECT 1 FROM json_each(control.disabled) WHERE value=?)""",
            (name,),
        ).fetchone():
            return False
        if name == "ollama":
            return self.cfg.ollama
        if name == "cloudflare" and not (
            self.cfg.cf_rights and re.fullmatch("[0-9a-f]{32}", self.cfg.keys.get("account", ""))
        ):
            return False
        return name in self.cfg.confirmed and bool(self.cfg.keys.get(name, "").strip())

    def _prior_usage(self, name: str, now: int) -> tuple[list[int], int]:
        """При изолированной проверке не обнуляем скользящие лимиты установки."""
        path = self.cfg.quota_history
        if not path:
            return [], 0
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                if db.execute("SELECT 1 FROM usage WHERE outcome='budget_violation'").fetchone():
                    raise Blocked("История установки содержит блокировку бюджета")
                if (
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='control'"
                    ).fetchone()
                    and db.execute(
                        """SELECT 1 FROM control WHERE mode='emergency'
                    OR EXISTS (SELECT 1 FROM json_each(control.disabled) WHERE value=?)""",
                        (name,),
                    ).fetchone()
                ):
                    raise Blocked("Маршрут выключен владельцем")
                starts = [
                    r[0]
                    for r in db.execute(
                        "SELECT started FROM usage WHERE provider=? AND started>?",
                        (name, now - 86400),
                    )
                ]
                pause = db.execute(
                    "SELECT coalesce(max(cooldown),0) FROM usage WHERE provider=?", (name,)
                ).fetchone()[0]
                return starts, pause
        except sqlite3.Error:
            raise Blocked("Не удалось сверить общий расход квот") from None

    def daily_limit(self, name: str) -> int:
        spec = CATALOG[name]
        if (
            name == "cloudflare"
            and self.cfg.scope == "007.2"
            and spec.model == "@cf/black-forest-labs/flux-1-schnell"
        ):
            return SERIES_CF_ATTEMPTS
        return spec.daily

    def usage_window(self, now: int) -> list[dict]:
        """Снимок суточного учёта. Не резервирует попытку и не обещает доступность API."""
        windows = []
        for name in CATALOG:
            daily = self.daily_limit(name)
            current = self.db.execute(
                "SELECT count(*) FROM usage WHERE provider=? AND started>?", (name, now - 86400)
            ).fetchone()[0]
            try:
                prior = len(self._prior_usage(name, now)[0])
            except Blocked:
                prior = None
            windows.append(
                dict(
                    provider=name,
                    daily=daily,
                    current=current,
                    prior=prior,
                    remaining=max(0, daily - current - prior) if prior is not None else None,
                )
            )
        return windows

    def reserve(self, name: str, task: str, *, mock: bool = False) -> int:
        if not self.enabled(name):
            raise Blocked("Провайдер выключен")
        spec = CATALOG[name]
        now = int(time.time())
        previous, pause = self._prior_usage(name, now)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not self.enabled(name):
                raise Blocked("Провайдер выключен оператором")
            if self.db.execute(
                "SELECT 1 FROM usage WHERE outcome='budget_violation' LIMIT 1"
            ).fetchone():
                raise Blocked("Расходы не подтверждены как нулевые. Сеть остановлена")
            starts = [
                row[0]
                for row in self.db.execute(
                    "SELECT started FROM usage WHERE provider=? AND started>? ORDER BY started DESC",
                    (name, now - 86400),
                )
            ]
            cooldown = (
                self.db.execute(
                    "SELECT max(cooldown) FROM usage WHERE provider=? AND cooldown>?", (name, now)
                ).fetchone()[0]
                or 0
            )
            starts = sorted(starts + previous, reverse=True)
            cooldown = max(cooldown, pause)
            daily = self.daily_limit(name)
            for window, limit in ((60, spec.minute), (86400, daily)):
                if len(starts) >= limit:
                    cooldown = max(cooldown, starts[limit - 1] + window)
            if cooldown > now:
                raise Unavailable("Квота или пауза провайдера", until=cooldown)
            row = self.db.execute(
                """INSERT INTO usage(provider,model,task,started,scope,purpose,mock)
                   VALUES(?,?,?,?,?,?,?) RETURNING id""",
                (name, spec.model, task, now, self.cfg.scope, purpose(task, self.benchmark), mock),
            ).fetchone()
            return row[0]

    def finish(
        self,
        request: int,
        outcome: str,
        tokens: int = 0,
        pause: int = 0,
        *,
        reason: str = "",
        reported: str | None = None,
    ) -> None:
        with self.db:
            changed = self.db.execute(
                """UPDATE usage SET outcome=?,tokens=?,cooldown=?,reason=?,reported_model=?
                   WHERE id=? AND outcome='reserved'""",
                (outcome, tokens, int(time.time()) + pause, reason, reported, request),
            ).rowcount
            if changed and outcome == "budget_violation":
                self.db.execute(
                    "UPDATE control SET mode='emergency',revision=revision+1 WHERE id=1"
                )

    def _check_post(
        self,
        name: str,
        task: str,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
    ) -> None:
        spec = CATALOG.get(name)
        if not spec:
            raise Blocked("Неизвестный провайдер")
        if not allowed(name, task, body) or not request_matches(
            self.cfg, name, task, headers, body
        ):
            raise Blocked("Параметры запроса вне бесплатного маршрута")
        if name == "cloudflare":
            account = self.cfg.keys.get("account", "")
            if (
                not self.cfg.cf_rights
                or not re.fullmatch("[0-9a-f]{32}", account)
                or url != f"{spec.url}/{account}/ai/run/{spec.model}"
            ):
                raise Blocked("Не подтверждён Workers AI")
        elif url != spec.url:
            raise Blocked("Неизвестный адрес")

    def post(
        self,
        name: str,
        task: str,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        transport: httpx.BaseTransport | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if not isinstance(body, dict):
            raise Blocked("Для генерации нужен объект JSON")
        return self._send(name, task, url, headers, body, transport)

    def _catalogue(self, name: str) -> tuple[str, dict[str, str]]:
        headers = {}
        if name == "ollama":
            url = "http://127.0.0.1:11434/api/tags"
        elif name == "cloudflare":
            account = self.cfg.keys.get("account", "")
            if not self.cfg.cf_rights or not re.fullmatch("[0-9a-f]{32}", account):
                raise Blocked("Не подтверждён Workers AI")
            spec = CATALOG[name]
            url = f"{spec.url}/{account}/ai/models/search?search=flux-1-schnell"
            headers = {"Authorization": "Bearer " + self.cfg.keys.get(name, "")}
        else:
            raise Blocked("Нет разрешённого каталога")
        return url, headers

    def discover(self, name: str, transport: httpx.BaseTransport | None = None) -> list[str]:
        """Читаем только каталог локальных моделей или карточку FLUX, без генерации."""
        url, headers = self._catalogue(name)
        req, data = self._send(name, "discover", url, headers, None, transport)
        rows = data.get("models" if name == "ollama" else "result")
        if not isinstance(rows, list) or data.get("success", True) is not True:
            self.finish(req, "invalid_schema")
            raise InvalidReply()
        names = [
            item["name"]
            for item in rows
            if isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and re.fullmatch(r"[a-zA-Z0-9._:/@+-]{1,160}", item["name"])
        ]
        if any(contains_key(self.cfg, item) for item in names):
            self.finish(req, "private_response")
            raise Blocked("Каталог содержит закрытые данные")
        self.finish(req, "ok" if CATALOG[name].model in names else "missing_model")
        return names

    def _backoff(self, name: str, header: str = "") -> int:
        now = int(time.time())
        if header:
            return retry_delay(header, now)
        # Отсчитываем только подряд идущие временные ошибки за последние сутки.
        consecutive = 0
        for (outcome,) in self.db.execute(
            """SELECT outcome FROM usage WHERE provider=? AND started>? AND outcome!='reserved'
               ORDER BY id DESC LIMIT 4""",
            (name, now - 86400),
        ):
            if outcome not in ("408", "425", "429", "invalid_response") and not outcome.startswith(
                "5"
            ):
                break
            consecutive += 1
        return min(3600, 300 * 2**consecutive)

    def _fail(self, request: int, name: str, code: int, header: str) -> None:
        if code == 402:
            self.finish(request, "budget_violation", reason="payment_required")
            raise Blocked("Запрошена оплата. Запросы остановлены")
        if code in (408, 425, 429) or 500 <= code < 600:
            reason = {408: "timeout", 425: "too_early", 429: "rate_limit"}.get(code, "server")
            now = int(time.time())
            pause = self._backoff(name, header)
            self.finish(request, str(code), pause=pause, reason=reason)
            raise Unavailable("Временная ошибка провайдера", until=now + pause)
        reason = "access" if code in (401, 403) else "missing_model" if code == 404 else "request"
        self.finish(request, str(code), reason=reason)
        raise RouteRejected(f"Проверьте доступ и параметры маршрута ({code})")

    def _send(
        self,
        name: str,
        task: str,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any] | None,
        transport: httpx.BaseTransport | None,
    ) -> tuple[int, dict[str, Any]]:
        if body is None:
            if task != "discover" or (url, headers) != self._catalogue(name):
                raise Blocked("Проверьте адрес и параметры каталога")
        else:
            self._check_post(name, task, url, headers, body)
        request = self.reserve(name, task, mock=isinstance(transport, httpx.MockTransport))
        try:
            with httpx.Client(
                timeout=100 if body is not None else 12,
                trust_env=False,
                transport=transport,
                follow_redirects=False,
            ) as client:
                response = client.request(
                    "POST" if body is not None else "GET", url, headers=headers, json=body
                )
        except (httpx.HTTPError, ValueError) as exc:
            pause = self._backoff(name)
            reason = "timeout" if isinstance(exc, httpx.TimeoutException) else "transport"
            self.finish(request, "invalid_response", pause=pause, reason=reason)
            raise Unavailable("Нет ответа провайдера", delay=pause) from None
        try:
            result = response.json()
        except (ValueError, RecursionError):
            result = None
        if isinstance(result, dict) and cost_alarm(result):
            self.finish(request, "budget_violation", reason="cost")
            raise Blocked("Провайдер сообщил о ненулевой стоимости. Запросы остановлены")
        header = response.headers.get("retry-after", "")
        if not response.is_success:
            self._fail(request, name, response.status_code, header)
        if not isinstance(result, dict):
            pause = self._backoff(name)
            self.finish(request, "invalid_response", pause=pause, reason="invalid_json")
            raise Unavailable("Ошибка формата ответа", delay=pause)
        # Маршрутизатор может вернуть явную ошибку внутри успешного HTTP-ответа.
        if isinstance(result.get("error"), dict):
            code = str(result["error"].get("code", ""))
            if re.fullmatch("[45][0-9]{2}", code):
                self._fail(request, name, int(code), header)
            self.finish(request, "invalid_schema", reason="provider_error")
            raise InvalidReply("Ошибка в ответе провайдера")
        return request, result


class Router:
    def __init__(
        self,
        db: Connection,
        cfg: Settings,
        transport: httpx.BaseTransport | None = None,
        *,
        order: tuple[str, ...] | None = None,
        benchmark: bool = False,
    ):
        if order is not None and not valid_routes(order):
            raise Blocked("Недопустимый список текстовых провайдеров")
        self.guard = BudgetGuard(db, cfg, benchmark=benchmark)
        self.transport = transport
        # Явный порядок эксперимента действует только в этом экземпляре.
        self.authors = cfg.authors if order is None else order
        self.reviewers = cfg.reviewers if order is None else order

    def available(self, task: str, exclude: str = "") -> list[str]:
        if task == "notes":
            route = ("ollama",)
        elif task == "probe":
            route = TEXT_PROVIDERS
        elif task == "review":
            route = self.reviewers
        else:
            route = self.authors
        return [n for n in route if n != exclude and self.guard.enabled(n)]

    def can_pair(self) -> bool:
        return any(self.available("review", name) for name in self.available("write"))

    def ask(
        self,
        task: str,
        prompt: str,
        *,
        exclude: str = "",
        validate: Callable[[Reply], None] | None = None,
    ) -> Reply:
        if task not in TASKS | {"notes"} or not 1 <= len(prompt) <= MAX_PROMPT:
            raise Blocked("Неизвестная задача или длина запроса")
        if PRIVATE.search(prompt) or contains_key(self.guard.cfg, prompt):
            raise Blocked("В запросе обнаружены контактные данные или секретный параметр")
        enabled = self.available(task, exclude)
        if validate is not None and task in ("write", "revise"):
            enabled = [n for n in enabled if self.available("review", n)]
        if not enabled:
            raise Blocked("Нет разрешённого бесплатного провайдера для этой роли")
        waits = []
        rejected = []
        for name in enabled:
            try:
                return self._call(
                    name,
                    task,
                    prompt,
                    editorial_review=task == "review" and bool(exclude),
                    validate=validate,
                )
            except RouteRejected as exc:
                rejected.append(exc)
            except Unavailable as exc:
                if exc.wait:
                    waits.append(exc.retry_at(int(time.time())))
        if waits:
            raise Unavailable("Квота или ошибка сервиса", until=min(waits))
        if len(rejected) == len(enabled):
            raise rejected[0]
        raise InvalidReply("Неверная структура ответа провайдеров")

    def inspect(
        self, prompt: str, image: bytes, *, validate: Callable[[Reply], None] | None = None
    ) -> Reply:
        if not image or len(image) > 16_000_000 or PRIVATE.search(prompt) or len(prompt) > 4000:
            raise Blocked("Проверьте иллюстрацию и подпись")
        return self._call("ollama", "inspect", prompt, image=image, validate=validate)

    def _call(
        self,
        name: str,
        task: str,
        prompt: str,
        *,
        image: bytes | None = None,
        editorial_review: bool = False,
        validate: Callable[[Reply], None] | None = None,
    ) -> Reply:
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
            if image is not None:
                body["format"] = INSPECTION_SCHEMA
                body["messages"][0]["images"] = [base64.b64encode(image).decode("ascii")]
        else:
            headers = {"Authorization": "Bearer " + key}
            body["max_completion_tokens" if name == "groq" else "max_tokens"] = 4096
            schema = None
            if editorial_review:
                schema = REVIEW_FORMAT
            elif task in ("write", "revise") and validate and not self.guard.benchmark:
                schema = DRAFT_FORMAT
            if name == "openrouter":
                body["provider"] = free_route()
                if schema:
                    body["max_tokens"] = STRUCTURED_TOKENS
                    body["response_format"] = schema
                    body["reasoning"] = {"effort": "low"}
            elif name == "groq" and task != "probe" and "json" in prompt.lower():
                body.update(
                    response_format=schema or {"type": "json_object"}, reasoning_effort="low"
                )
        req, out = self.guard.post(name, task, spec.url, headers, body, self.transport)
        tokens = 0
        reported = out.get("model") or out.get("modelVersion")
        if isinstance(reported, str) and (
            PRIVATE.search(reported) or contains_key(self.guard.cfg, reported)
        ):
            self.guard.finish(req, "private_response")
            raise Blocked("Имя модели содержит закрытые данные")
        if not isinstance(reported, str) or not re.fullmatch(
            r"[a-zA-Z0-9._:/@+-]{1,160}", reported
        ):
            reported = None
        reason = "envelope"
        try:
            if name == "gemini":
                tokens = out.get("usageMetadata", {}).get("totalTokenCount", 0)
                choice = out["candidates"][0]
                finish = choice.get("finishReason")
                content = choice["content"]["parts"][-1]["text"]
            elif name == "ollama":
                counts = (out.get("prompt_eval_count", 0), out.get("eval_count", 0))
                if any(type(n) is not int or n < 0 for n in counts):
                    reason = "tokens"
                    raise ValueError
                tokens = sum(counts)
                finish = out.get("done_reason")
                content = out["message"]["content"]
            else:
                tokens = out.get("usage", {}).get("total_tokens", 0)
                choice = out["choices"][0]
                finish = choice.get("finish_reason")
                content = choice["message"]["content"]
            if type(tokens) is not int or not 0 <= tokens <= 10_000_000:
                reason = "tokens"
                raise ValueError
            if finish in ("length", "MAX_TOKENS"):
                reason = "truncated"
                raise ValueError
            if finish in ("content_filter", "SAFETY", "RECITATION"):
                reason = "filtered"
                raise ValueError
            if not isinstance(content, str) or not content.strip():
                reason = "empty_content"
                raise ValueError
        except (IndexError, KeyError, AttributeError, TypeError, ValueError):
            self.guard.finish(
                req,
                "invalid_schema",
                tokens if type(tokens) is int and 0 <= tokens <= 10_000_000 else 0,
                reason=reason,
                reported=reported,
            )
            raise InvalidReply from None
        if PRIVATE.search(content) or contains_key(self.guard.cfg, content):
            self.guard.finish(req, "private_response", tokens)
            raise Blocked("Ответ содержит закрытые данные и не сохранён")
        reply = Reply(content.strip(), name, reported or spec.model, tokens or None, reported)
        if validate is not None:
            try:
                validate(reply)
            except InvalidReply as exc:
                self.guard.finish(
                    req, "invalid_schema", tokens, reason=exc.reason, reported=reported
                )
                raise
            except Blocked:
                self.guard.finish(req, "blocked", tokens, reason="policy", reported=reported)
                raise
        self.guard.finish(req, "ok", tokens, reported=reported)
        return reply
