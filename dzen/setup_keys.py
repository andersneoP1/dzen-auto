"""Локальная форма Windows. Ключи никогда не передаются в командной строке."""

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import webbrowser
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream

from .config import ROOT, Settings, load
from .db import connect
from .providers import CATALOG, BudgetGuard, InvalidReply, Router, Unavailable
from .queue import Blocked


@dataclass(frozen=True)
class Step:
    name: str
    title: str
    url: str
    hint: str
    fields: tuple[str, ...]


STEPS = (
    Step(
        "gemini",
        "Gemini",
        "https://aistudio.google.com/apikey",
        "В Google AI Studio нажмите Create API key. Выберите проект без биллинга. "
        "Скопируйте ключ и вставьте его в поле ниже.",
        ("GEMINI_API_KEY",),
    ),
    Step(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/settings/keys",
        "Нажмите Create Key, задайте имя и скопируйте ключ. "
        "Используйте аккаунт без платных кредитов и автопополнения.",
        ("OPENROUTER_API_KEY",),
    ),
    Step(
        "groq",
        "Groq",
        "https://console.groq.com/keys",
        "В разделе API Keys нажмите Create API Key. Дайте ключу имя, "
        "подтвердите создание и скопируйте ключ проекта на Free.",
        ("GROQ_API_KEY",),
    ),
    Step(
        "cloudflare",
        "Cloudflare Workers AI",
        "https://dash.cloudflare.com/?to=/:account/ai/workers-ai",
        "Выберите бесплатный аккаунт. В Workers AI → Use REST API скопируйте Account ID "
        "и создайте API Token для Workers AI только этого аккаунта. Не используйте Global API Key.",
        ("CF_ACCOUNT_ID", "CF_API_TOKEN"),
    ),
)
KEYS = {
    "GEMINI_API_KEY": "gemini",
    "GROQ_API_KEY": "groq",
    "OPENROUTER_API_KEY": "openrouter",
    "CF_ACCOUNT_ID": "account",
    "CF_API_TOKEN": "cloudflare",
}


def ensure_env(root: Path) -> Path:
    path = root / ".env"
    if path.is_symlink():
        raise ValueError
    if not path.exists():
        template = (root / ".env.example").read_bytes()
        with path.open("xb") as out:
            out.write(template)
    return path


WORK_FIELDS = {
    "DA_CONTACT_URL",
    "DA_FEEDS",
    "DA_PRIMARY_DOMAINS",
    "DA_DAILY",
    "DA_MIN_INTERVAL_MINUTES",
    "DA_PUBLICATION_DAILY",
    "DA_PUBLICATION_MIN_INTERVAL_MINUTES",
    "DA_AUTHOR_ROUTES",
    "DA_REVIEW_ROUTES",
    "DA_OLLAMA",
    "DA_INSPECT_VISUALS",
    "DA_TELEGRAM_ENABLED",
    "DA_FETCH_FULL",
}


def save_env(path: Path, updates: dict[str, str]) -> None:
    """Сохраняем комментарии и посторонние параметры. Проверяем копию до замены."""
    if (
        path.is_symlink()
        or not updates.keys()
        <= KEYS.keys() | WORK_FIELDS | {"DA_FREE_ONLY_CONFIRMED", "DA_CF_RIGHTS_CONFIRMED"}
        or any(
            (
                not re.fullmatch(r"[a-zA-Z0-9._,~/+=:-]+", v)
                if k in KEYS
                else any(c.isspace() or ord(c) < 32 or c in "'\"\\" for c in v)
            )
            for k, v in updates.items()
        )
    ):
        raise ValueError
    raw = path.read_bytes()
    source = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in source else "\n"
    parts = []
    for line in parse_stream(io.StringIO(source)):
        if line.error:
            raise ValueError
        if line.key in updates:
            parts.append(re.match(r"\s*", line.original.string)[0])
        else:
            parts.append(line.original.string)
    prefix = "".join(parts)
    if prefix and not prefix.endswith(("\n", "\r")):
        prefix += newline
    result = prefix + "".join(f"{key}={value}{newline}" for key, value in updates.items())
    expected = dict(dotenv_values(stream=io.StringIO(source), interpolate=False)) | updates
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".env.") as folder:
        old, new = Path(folder) / "old", Path(folder) / "new"
        old.write_bytes(raw)
        new.write_bytes(result.encode("utf-8"))
        if (
            old.read_bytes() != raw
            or path.read_bytes() != raw
            or (dotenv_values(new, interpolate=False) != expected)
        ):
            raise ValueError
        os.replace(new, path)


def candidate(
    cfg: Settings, step: Step, fields: dict[str, str], free: bool, rights: bool
) -> tuple[Settings, dict[str, str]]:
    if not free or (step.name == "cloudflare" and not rights):
        raise Blocked("Подтвердите условия или пропустите этот шаг.")
    changes = {}
    keys = cfg.keys.copy()
    for field in step.fields:
        value = fields[field].strip() or keys.get(KEYS[field], "")
        if not re.fullmatch(r"[a-zA-Z0-9._~/+=:-]{8,512}", value):
            raise Blocked("Проверьте заполнение полей. Вставляйте только само значение.")
        if field == "CF_ACCOUNT_ID" and not re.fullmatch("[0-9a-f]{32}", value):
            raise Blocked("Account ID должен содержать 32 шестнадцатеричные цифры.")
        if field in os.environ and value != keys.get(KEYS[field]):
            raise Blocked("Переменная Windows имеет приоритет. Уберите её перед заменой ключа.")
        if field not in os.environ:
            changes[field] = value
        keys[KEYS[field]] = value
    confirmed = cfg.confirmed | {step.name}
    if "DA_FREE_ONLY_CONFIRMED" not in os.environ:
        changes["DA_FREE_ONLY_CONFIRMED"] = ",".join(sorted(confirmed))
    elif step.name not in cfg.confirmed:
        raise Blocked("Список тарифов задан переменной Windows и имеет приоритет.")
    if step.name == "cloudflare":
        if "DA_CF_RIGHTS_CONFIRMED" in os.environ and not cfg.cf_rights:
            raise Blocked("Разрешение Workers AI выключено в переменных Windows.")
        changes["DA_CF_RIGHTS_CONFIRMED"] = "1"
    return replace(cfg, confirmed=confirmed, keys=keys, cf_rights=cfg.cf_rights or rights), changes


def check(cfg: Settings, name: str) -> str:
    cfg = replace(cfg, scope="007.2")
    with closing(connect(cfg.home)) as db:
        if name in ("ollama", "cloudflare"):
            names = BudgetGuard(db, cfg).discover(name)
            if name == "ollama":
                return "Ollama   ·   " + (", ".join(names)[:90] or "нет локальных моделей")
            if CATALOG[name].model not in names:
                return "Ключ принят, но модель FLUX.1 schnell не найдена в каталоге."
            return "Workers AI доступен. FLUX.1 schnell найден в каталоге."
        router = Router(db, replace(cfg, confirmed=frozenset({name})))
        router.ask("probe", 'Верни только JSON {"ok":true} без пояснений.')
        return "Получен ответ модели. Нажмите «Сохранить» для продолжения."


def main() -> None:
    import tkinter as tk
    from tkinter import messagebox, ttk

    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    root.title("Dzen Auto   ·   Настройка API")
    root.configure(background="#f3f6fa")
    root.resizable(False, False)
    try:
        path = ensure_env(ROOT)
        cfg = load()
        folder = cfg.home / "review-007.2"
        folder.mkdir(parents=True, exist_ok=True)
    except Exception:
        messagebox.showerror(
            "Dzen Auto", "Не удалось открыть настройки. Проверьте .env и папку проекта."
        )
        root.destroy()
        return
    pool = ThreadPoolExecutor(max_workers=1)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=("Segoe UI", 10), background="#f3f6fa", foreground="#17263d")
    style.configure("TButton", padding=(12, 9), background="#e3eaf3", borderwidth=0)
    style.configure("Go.TButton", background="#006a58", foreground="white")
    style.map("Go.TButton", background=[("active", "#005446"), ("disabled", "#647986")])
    style.configure("TProgressbar", background="#00816d", troughcolor="#dce4ef", borderwidth=0)
    frame = ttk.Frame(root, padding=(26, 22))
    frame.pack()
    page = 0
    selected: list[str] = []
    status = tk.StringVar()
    models = tk.StringVar(value="Ollama   ·   поиск установленных моделей…")

    def poll(future: Future[str], label: tk.StringVar, buttons: list[ttk.Button]) -> None:
        if not future.done():
            root.after(100, poll, future, label, buttons)
            return
        try:
            label.set(future.result())
        except InvalidReply:
            label.set("Не удалось разобрать ответ сервиса.")
        except Unavailable:
            label.set("Временная пауза. Проверьте доступность сервиса или дождитесь сброса квоты.")
        except Blocked as exc:
            label.set(str(exc))
        except Exception:
            label.set("Проверка не удалась. Проверьте сеть и локальную базу.")
        for button in buttons:
            button.configure(state="normal")

    def draw() -> None:
        nonlocal page
        for child in frame.winfo_children():
            child.destroy()
        if page == len(STEPS):
            handoff = folder / "setup.json"
            tmp = handoff.with_suffix(".tmp")
            tmp.write_text(json.dumps({"selected": selected}), encoding="utf-8")
            tmp.replace(handoff)
            if (ROOT / "dzen" / "series.py").exists():
                subprocess.Popen(
                    [sys.executable, "-m", "dzen.series", "--watch", "--open"],
                    cwd=ROOT,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            ttk.Label(frame, text="Настройка завершена", font=("Segoe UI", 17, "bold")).pack()
            ttk.Label(
                frame, text="Продолжение автоматически. Это окно закроется через 4 секунды."
            ).pack(pady=14)
            ttk.Label(frame, textvariable=models).pack()
            root.after(4000, root.destroy)
            return
        step = STEPS[page]
        current = load()
        status.set("Проверка использует один запрос из общей квоты. Сохранение не тратит квоту.")
        ttk.Label(
            frame,
            text=f"DZEN AUTO      /      API     •     ШАГ {page + 1} ИЗ {len(STEPS)}",
            foreground="#006a58",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w")
        ttk.Progressbar(frame, value=page + 1, maximum=len(STEPS)).pack(fill="x", pady=(9, 16))
        ttk.Label(frame, text=step.title, font=("Segoe UI", 19, "bold")).pack(anchor="w")
        ttk.Label(frame, text=step.hint, wraplength=540, justify="left").pack(
            anchor="w", pady=(6, 9)
        )
        entries = {}
        for field in step.fields:
            saved = (
                "    •    сохранено, оставьте пустым для повторного использования"
                if current.keys.get(KEYS[field])
                else ""
            )
            ttk.Label(frame, text=field + saved, font=("Segoe UI", 9)).pack(anchor="w", pady=(5, 3))
            entry = ttk.Entry(
                frame, show="●", font=("Segoe UI", 12), width=48, exportselection=False
            )
            entry.pack(fill="x", ipady=5)
            entry.bind("<<Copy>>", lambda _: "break")
            entry.bind("<<Cut>>", lambda _: "break")
            entry.bind("<Button-3>", lambda e: e.widget.event_generate("<<Paste>>"))
            entries[field] = entry
        free, rights = tk.BooleanVar(), tk.BooleanVar()
        ttk.Checkbutton(
            frame,
            text="Я проверил бесплатный тариф. Списания и автопополнение исключены.",
            variable=free,
        ).pack(anchor="w", pady=(14, 4))
        if step.name == "cloudflare":
            ttk.Checkbutton(
                frame,
                text="Я проверил права на использование изображений Workers AI и FLUX.",
                variable=rights,
            ).pack(anchor="w", pady=(0, 4))
        ttk.Label(frame, textvariable=status, wraplength=540, foreground="#175285").pack(
            anchor="w", pady=8
        )
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(5, 14))
        buttons = []

        def advance() -> None:
            nonlocal page
            page += 1
            draw()

        def apply(save: bool) -> None:
            try:
                updated, changes = candidate(
                    load(), step, {k: v.get() for k, v in entries.items()}, free.get(), rights.get()
                )
                if save:
                    save_env(path, changes)
                    selected.append(step.name)
                    advance()
                else:
                    status.set("Проверяем доступ…")
                    for button in buttons:
                        button.configure(state="disabled")
                    poll(pool.submit(check, updated, step.name), status, buttons)
            except Blocked as exc:
                status.set(str(exc))
            except Exception:
                status.set("Не удалось сохранить настройки. Проверьте .env и права на запись.")

        def open_site() -> None:
            if not webbrowser.open_new_tab(step.url):
                status.set("Откройте в браузере " + step.url)

        for caption, action in (
            ("Открыть сайт", open_site),
            ("Проверить", lambda: apply(False)),
            ("Сохранить", lambda: apply(True)),
            ("Пропустить", advance),
        ):
            button = ttk.Button(
                row,
                text=caption,
                command=action,
                style="Go.TButton" if caption == "Сохранить" else "TButton",
            )
            button.pack(side="left", padx=(0, 7), expand=True, fill="x")
            buttons.append(button)
        ttk.Label(
            frame, textvariable=models, font=("Segoe UI", 9), foreground="#466077", wraplength=540
        ).pack(anchor="w")
        root.after(150, open_site)
        next(iter(entries.values())).focus_set()

    draw()
    poll(pool.submit(check, cfg, "ollama"), models, [])
    root.mainloop()
    pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    main()
