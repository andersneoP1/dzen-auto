"""Общий мастер Windows. До сохранения данные находятся только в памяти формы."""

import argparse
import os
import sys
import tkinter as tk
import webbrowser
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import ttk

from .config import ROOT, load
from .control.setup import BOT_FATHER
from .db import connect
from .onboarding import Account, Plan, persist, plan, public_fields, resume, validate_options
from .pipeline import demo
from .queue import Blocked
from .runtime.__main__ import start
from .runtime.instance import Instance
from .setup_keys import KEYS, STEPS

TITLES = ("Редакция", "Модели", "Telegram", "Проверка", "Запуск")


class Wizard:
    def __init__(self, window: tk.Tk, root: Path):
        self.window = window
        self.root = root
        self.cfg = load(root=root)
        self.fields = {k: tk.StringVar(window, value=v) for k, v in public_fields(self.cfg).items()}
        self.keys = {k: tk.StringVar(window) for k in KEYS}
        self.confirmed = {s.name: tk.BooleanVar(window) for s in STEPS}
        self.rights = tk.BooleanVar(window)
        self.use_bot = tk.BooleanVar(window)
        self.owner = tk.StringVar(window)
        self.token = tk.StringVar(window)
        self.notice = tk.StringVar(window)
        self.phase = tk.StringVar(window)
        self.mode = ""
        self.page = 0
        self.proposal: Plan | None = None
        window.title("Dzen Auto · Первый запуск")
        window.configure(bg="#f5f7fa")
        style = ttk.Style(window)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background="#f5f7fa", foreground="#17263d")
        style.configure("TButton", padding=(10, 7), background="#e2e8ee", borderwidth=0)
        style.configure("Primary.TButton", background="#006754", foreground="white")
        style.map("Primary.TButton", background=[("active", "#005444"), ("disabled", "#697985")])
        style.configure("TProgressbar", background="#006754", troughcolor="#dce4ef", borderwidth=0)
        shell = ttk.Frame(window, padding=(24, 18))
        shell.pack(fill="both", expand=True)
        ttk.Label(
            shell, textvariable=self.phase, foreground="#006754", font=("Segoe UI", 10, "bold")
        ).pack(anchor="w")
        self.progress = ttk.Progressbar(shell, maximum=len(TITLES))
        self.progress.pack(fill="x", pady=(8, 12))
        self.bottom = ttk.Frame(shell)
        self.bottom.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Label(
            shell, textvariable=self.notice, wraplength=694, foreground="#854000", justify="left"
        ).pack(side="bottom", anchor="w", pady=4)
        canvas = tk.Canvas(shell, highlightthickness=0, background="#f5f7fa", width=720, height=440)
        bar = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(fill="both", expand=True)
        self.body = ttk.Frame(canvas)
        target = canvas.create_window(0, 0, window=self.body, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(target, width=e.width))
        self.body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        window.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-int(e.delta / 120), "units"))
        self.canvas = canvas
        self.show(0)
        window.update_idletasks()
        width = min(max(775, window.winfo_reqwidth()), window.winfo_screenwidth() - 40)
        height = min(max(630, window.winfo_reqheight()), window.winfo_screenheight() - 90)
        window.geometry(f"{width}x{height}")

    def line(self, text: str, *, heading: bool = False) -> None:
        ttk.Label(
            self.body,
            text=text,
            wraplength=688,
            justify="left",
            font=("Segoe UI", 16, "bold") if heading else ("Segoe UI", 10),
        ).pack(anchor="w", pady=(4, 6))

    def entry(self, label: str, variable: tk.StringVar, *, hidden: bool = False) -> ttk.Entry:
        row = ttk.Frame(self.body)
        row.pack(fill="x", pady=3, padx=(0, 12))
        ttk.Label(row, text=label, width=30).pack(side="left")
        box = ttk.Entry(
            row, textvariable=variable, show="●" if hidden else "", exportselection=False
        )
        box.pack(side="left", fill="x", expand=True, ipady=3)
        if hidden:
            for event in ("<<Copy>>", "<<Cut>>"):
                box.bind(event, lambda _: "break")
        return box

    def button(
        self, label: str, action: Callable[[], object], *, primary: bool = False
    ) -> ttk.Button:
        button = ttk.Button(
            self.bottom,
            text=label,
            command=lambda: self.safe(action),
            style="Primary.TButton" if primary else "TButton",
        )
        button.pack(side="right" if primary else "left", padx=(0, 6))
        return button

    def safe(self, action: Callable[[], object]) -> None:
        self.notice.set("")
        try:
            action()
        except Blocked as exc:
            self.notice.set(str(exc))
        except Exception:
            self.notice.set(
                "Не удалось выполнить шаг. Проверьте конфигурацию, права записи и запуск других процессов."
            )

    def values(self) -> dict[str, str]:
        return {k: v.get() for k, v in self.fields.items()}

    def accounts(self) -> dict[str, Account]:
        return {
            s.name: Account(
                {k: self.keys[k].get() for k in s.fields},
                self.confirmed[s.name].get(),
                s.name == "cloudflare" and self.rights.get(),
            )
            for s in STEPS
        }

    def collect(self) -> Plan:
        return plan(
            self.root,
            self.values(),
            self.accounts(),
            telegram=self.use_bot.get(),
            owner=self.owner.get(),
            token=self.token.get(),
        )

    def show(self, page: int) -> None:
        if page > self.page:
            if page == 1:
                validate_options(self.root, self.values())
            elif page == 2:
                plan(self.root, self.values(), self.accounts())
            elif page == 3:
                self.proposal = self.collect()
        self.page = page
        self.phase.set(
            f"DZEN AUTO    /    ШАГ {page + 1} ИЗ {len(TITLES)}     ·     {TITLES[page]}"
        )
        self.progress.configure(value=page + 1)
        self.notice.set("")
        for area in (self.body, self.bottom):
            for widget in area.winfo_children():
                widget.destroy()
        self.canvas.yview_moveto(0)
        if 0 < page < 4:
            self.button("Назад", lambda: self.show(page - 1))
        if page < 3:
            self.button("Далее", lambda: self.show(page + 1), primary=True)
        (self.editor, self.providers, self.telegram, self.summary, self.launch)[page]()

    def editor(self) -> None:
        self.line("Откуда брать темы и куда вести читателя", heading=True)
        self.line(
            "Укажите открытые адреса HTTPS. Несколько лент и доменов разделяйте запятыми. Без лент можно добавить документы позднее. Демо доступно без настроек."
        )
        for key, label in (
            ("DA_CONTACT_URL", "Страница услуги"),
            ("DA_FEEDS", "Ленты RSS или Atom"),
            ("DA_PRIMARY_DOMAINS", "Приоритетные домены"),
        ):
            self.entry(label, self.fields[key])
        self.option("DA_FETCH_FULL", "Дополнять анонсы документами с того же домена")
        self.line("Два календаря по Москве", heading=True)
        self.line(
            "Подготовка в 09:00 и 14:00, третье задание в 18:00. Время выпуска каждой согласованной версии назначает автор."
        )
        for key, label in (
            ("DA_DAILY", "Готовить за день · 2 или 3"),
            ("DA_MIN_INTERVAL_MINUTES", "Интервал подготовки, мин"),
            ("DA_PUBLICATION_DAILY", "Выпусков за день · 1–3"),
            ("DA_PUBLICATION_MIN_INTERVAL_MINUTES", "Интервал выпуска, мин"),
        ):
            self.entry(label, self.fields[key])
        self.button("Демо без сети", self.offline_demo)

    def offline_demo(self) -> None:
        cfg = load(True, root=self.root)
        with Instance(cfg.home), closing(connect(cfg.home)) as db:
            path = demo(db, cfg)
        self.notice.set(f"Демонстрационные комплекты сохранены в {path}")

    def option(self, key: str, label: str) -> None:
        ttk.Checkbutton(
            self.body, text=label, variable=self.fields[key], onvalue="1", offvalue="0"
        ).pack(anchor="w", pady=3)

    def providers(self) -> None:
        self.line("Разрешите только бесплатные аккаунты", heading=True)
        self.line(
            "Каждая отметка подтверждает бесплатный тариф без списаний и автопополнения. Пропущенные службы будут выключены, старые ключи останутся на диске. Проверок API и запуска сравнения нет."
        )
        for step in STEPS:
            row = ttk.Frame(self.body)
            row.pack(fill="x", pady=(7, 2))
            ttk.Checkbutton(
                row, text=step.title + " · тариф проверен", variable=self.confirmed[step.name]
            ).pack(side="left")
            ttk.Button(
                row, text="Открыть кабинет", command=lambda s=step: webbrowser.open_new_tab(s.url)
            ).pack(side="right", padx=12)
            for key in step.fields:
                saved = " · сохранён" if self.cfg.keys.get(KEYS[key]) else ""
                self.entry(key + saved, self.keys[key], hidden=True)
        ttk.Checkbutton(
            self.body,
            text="Подтверждаю права на использование изображений Workers AI и FLUX",
            variable=self.rights,
        ).pack(anchor="w", pady=4)
        self.line("Маршруты по приоритету", heading=True)
        self.line(
            "Вводите gemini, openrouter и groq через запятую. Рецензент должен отличаться от автора. Сохранённый ключ используется при пустом поле и подтверждённом тарифе."
        )
        self.entry("План, текст и доработка", self.fields["DA_AUTHOR_ROUTES"])
        self.entry("Независимая рецензия", self.fields["DA_REVIEW_ROUTES"])
        self.option("DA_OLLAMA", "Использовать установленную Qwen через локальную Ollama")
        self.option("DA_INSPECT_VISUALS", "Проверять обе иллюстрации локально перед допуском")

    def telegram(self) -> None:
        self.line("Личный пульт в Telegram", heading=True)
        self.line(
            "Создайте отдельного бота командой /newbot у BotFather. Укажите свой числовой User ID, без @ и имени канала. Проверьте ID дважды, он определяет доступ к материалам и управлению."
        )
        ttk.Button(
            self.body, text="Открыть BotFather", command=lambda: webbrowser.open_new_tab(BOT_FATHER)
        ).pack(anchor="w", pady=8)
        ttk.Checkbutton(
            self.body, text="Подключить Telegram при запуске процесса", variable=self.use_bot
        ).pack(anchor="w", pady=6)
        self.entry("User ID владельца", self.owner)
        self.entry("Токен бота", self.token, hidden=True)
        if (self.root / "local/telegram.json").is_file():
            self.line(
                "Найдены настройки бота. Для повторного использования поставьте отметку и оставьте оба поля пустыми."
            )
        self.line(
            "Чтобы пропустить Telegram, оставьте поля и отметку пустыми. Пульт можно подключить позднее. Ключи и токен хранятся локально в открытом виде. Не передавайте файлы настроек другим людям."
        )

    def summary(self) -> None:
        if self.proposal is None:
            raise Blocked("Проверьте параметры")
        cfg = self.proposal.cfg
        self.line("Проверьте выбранные службы", heading=True)
        self.line("Подтверждены владельцем · " + (", ".join(sorted(cfg.confirmed)) or "нет"))
        self.line(
            f"Автор · {' → '.join(cfg.authors)}\nРецензент · {' → '.join(cfg.reviewers)}\n"
            f"Лент · {len(cfg.feeds)}    Telegram · {'включён' if cfg.telegram_enabled else 'пропущен'}\n"
            f"Подготовка · до {cfg.daily} за сутки, {cfg.interval // 60} мин\n"
            f"Выпуск · до {cfg.publication_daily} за сутки, {cfg.publication_interval // 60} мин"
        )
        if self.proposal.warnings:
            self.line("Что осталось настроить", heading=True)
            self.line("\n".join(self.proposal.warnings))
        self.line(
            "После сохранения обработка останется на паузе. Прежние ограничения пульта сохраняются. Существующая база и изображения будут скопированы перед обновлением. Автозапуск Windows не меняется."
        )
        self.button("Сохранить на паузе", self.store, primary=True)

    def store(self) -> None:
        proposal = self.collect()
        if proposal != self.proposal:
            raise Blocked("Параметры изменились. Вернитесь на предыдущий шаг и проверьте настройки")
        self.mode = persist(self.root, proposal)
        self.cfg = proposal.cfg
        for variable in (*self.keys.values(), self.token):
            variable.set("")
        self.proposal = None
        self.show(4)

    def launch(self) -> None:
        self.line("Настройки сохранены", heading=True)
        self.line(
            "Для последующих запусков используйте start.bat. Проверка состояния — status.bat, завершение — stop.bat."
        )
        self.button("Закрыть", self.window.destroy)
        if self.mode == "emergency":
            self.line("Сохранена аварийная блокировка. Сверьте причину в diagnostics.bat.")
            return
        self.line(
            "Процесс запускается отдельно от редакции. Если вы выбрали Telegram, после запуска начнётся опрос бота и доставка уведомлений. В личном чате отправьте /start."
        )
        self.line(
            "Включайте обработку только после проверки тарифов, источников и адресов. Она использует бесплатные квоты. В Студию материал переносит автор вручную."
        )
        self.start_button = self.button("Запустить процесс", self.start_process, primary=True)

    def start_process(self) -> None:
        if load(root=self.root) != self.cfg:
            raise Blocked("Настройки изменились. Проверьте их перед запуском")
        pid = start(self.cfg, no_bot=not self.cfg.telegram_enabled)
        self.start_button.destroy()
        self.line(
            f"Фоновый процесс запущен · PID {pid}. Для работы в чате откройте «Запуск и остановка»."
        )
        self.resume_button = self.button("Включить обработку", self.enable, primary=True)

    def enable(self) -> None:
        resume(self.cfg)
        self.resume_button.destroy()
        self.line("Обработка включена. Можно закрыть мастер.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Первый запуск Dzen Auto")
    parser.add_argument(
        "--check", action="store_true", help="Построить форму без сети, сохранения и показа окна"
    )
    args = parser.parse_args()
    window = tk.Tk()
    window.withdraw()
    if args.check:
        # Изолируем только процесс самопроверки, даже если у владельца есть переменные Windows.
        for key in list(os.environ):
            if key.startswith("DA_") or key in KEYS:
                os.environ.pop(key)
        with TemporaryDirectory() as temp:
            wizard = Wizard(window, Path(temp).resolve())
            for page in (1, 2, 3, 2, 1, 0, 1, 2, 3, 4):
                wizard.show(page)
                window.update_idletasks()
            if (
                any(v.get() for v in wizard.confirmed.values())
                or wizard.use_bot.get()
                or wizard.rights.get()
                or list(Path(temp).iterdir())
            ):
                raise RuntimeError("Нарушена изоляция формы")
        window.destroy()
        print("Пять экранов мастера проверены без сети и записи настроек")
        return 0
    Wizard(window, ROOT)
    window.deiconify()
    window.mainloop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        sys.exit(
            f"Проверьте Python 3.13 с Tcl/Tk, настройки и права на папку. Ошибка {type(exc).__name__}"
        )
