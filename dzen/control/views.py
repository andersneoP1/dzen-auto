"""Русские экраны пульта. Кнопки несут только идентификаторы и версии."""

import json
from dataclasses import dataclass, field
from sqlite3 import Connection

from ..automation import editions as ed
from ..automation import studio
from ..automation.releases import PENDING, local
from ..automation.settings import control, effective, preparation_warnings, quota
from ..config import SERVICES, Settings, service_url
from ..queue import Blocked
from ..research import plan
from ..studio import Mode

Button = tuple[str, str]
Rows = list[list[Button]]

MENU: Rows = [
    [("Сводка", "summary"), ("Статьи", "articles")],
    [("Контент-план", "topics"), ("Изображения", "images")],
    [("Публикации", "pubs"), ("Нейросети и квоты", "quota")],
    [("Аналитика", "stats"), ("Настройки", "settings")],
    [("Журнал ошибок", "errors"), ("Запуск и остановка", "power")],
    [("Аварийная остановка", "stop")],
]
STATUS = {
    "paused": "Пауза",
    "running": "В работе",
    "emergency": "Аварийная остановка",
    "research": "Изучение темы",
    "noted": "Заметки",
    "outlined": "План текста",
    "revision": "Доработка",
    "accepted": "Текст принят",
    "draft": "Черновик",
    "review": "В очереди на рецензию",
    "changes": "Есть замечания",
    "reviewed": "На согласовании",
    "rejected": "Отклонено",
    "approved": "Согласовано",
    "queued": "В календаре",
    "sending": "Передача",
    "uncertain": "Нужна сверка",
    "handoff": "У автора",
    "studio_draft": "Черновик в Студии",
    "scheduled": "Отложено в Студии",
    "processing": "В обработке",
    "blocked": "Заблокировано",
    "published": "Опубликовано",
    "simulated": "Учебная квитанция",
    "waiting": "Ожидание",
    "ready": "Ожидает",
    "failed": "Ошибка",
    "skipped": "Пропущено",
    "done": "Готово",
    "planned": "В плане",
    "held": "На паузе",
    "assigned": "Назначено",
}
PAGE = 5


@dataclass
class Screen:
    text: str
    rows: Rows = field(default_factory=list)
    back: str = "home"
    prompt: str = ""
    photo: tuple[int, str] | None = None
    document: int | None = None

    def keyboard(self) -> Rows:
        nav = []
        if self.back not in ("home", ""):
            nav.append(("‹ Назад", self.back))
        if self.back:
            nav.append(("В меню", "home"))
        return self.rows + ([nav] if nav else [])


def date(stamp: int | None) -> str:
    return local(stamp).strftime("%d.%m %H:%M") if stamp is not None else "—"


def excerpt(value: str, size: int = 42) -> str:
    text = " ".join(value.split())
    return text if len(text) <= size else text[: size - 1] + "…"


def pages(total: int, index: int, route: str) -> Rows:
    if index < 0 or index >= max(1, total):
        raise Blocked("Обновите список")
    line = []
    if index:
        line.append(("‹ Раньше", f"{route}:{index - 1}"))
    if index + 1 < total:
        line.append(("Дальше ›", f"{route}:{index + 1}"))
    return [line] if line else []


def segment(text: str, index: int, route: str, back: str) -> Screen:
    # Не разрываем абзацы, кроме единичного большого фрагмента.
    chunks = []
    while len(text) > 1750:
        edge = text.rfind("\n", 0, 1750)
        if edge < 700:
            edge = 1750
        chunks.append(text[:edge])
        text = text[edge:].lstrip("\n")
    chunks.append(text)
    nav = pages(len(chunks), index, route)
    return Screen(f"{chunks[index]}\n\n{index + 1} из {len(chunks)}", nav, back)


def home(db: Connection, cfg: Settings) -> Screen:
    opts = control(db)
    label = "Учебный режим" if cfg.demo else "Пульт автора"
    return Screen(
        f"Dzen Auto · {label}\n{STATUS[opts['mode']]} · МСК\n"
        f"Подготовка до {effective(db, cfg).daily} в сутки · выпуск до {effective(db, cfg).publication_daily}",
        MENU,
        back="",
    )


def summary(db: Connection, cfg: Settings, now: int) -> Screen:
    today = local(now).replace(hour=0, minute=0, second=0, microsecond=0)
    counts = db.execute(
        """SELECT count(*) FILTER(WHERE state='reviewed'),
        count(*) FILTER(WHERE state='queued'),count(*) FILTER(WHERE state='published' AND published>=?),
        count(*) FILTER(WHERE state IN ('uncertain','sending','handoff','studio_draft','scheduled','processing'))
        FROM publications WHERE demo=?""",
        (int(today.timestamp()), cfg.demo),
    ).fetchone()
    jobs = db.execute(
        "SELECT state,count(*) FROM jobs WHERE kind!=? GROUP BY state", (studio.JOB,)
    ).fetchall()
    stats = (
        " · ".join(f"{STATUS[s]} {n}" for s, n in jobs if s not in ("done", "skipped"))
        or "Нет активных заданий"
    )
    next_item = db.execute(
        "SELECT min(due) FROM publications WHERE state='queued' AND demo=?", (cfg.demo,)
    ).fetchone()[0]
    warnings = preparation_warnings(db, cfg)
    advice = "\n\nПеред подготовкой\n" + "\n".join(warnings) if warnings else ""
    return Screen(
        f"Сводка · {date(now)} МСК\n{STATUS[control(db)['mode']]}\n\n"
        f"На согласовании {counts[0]}\nВ календаре {counts[1]} · ближний выпуск {date(next_item)}\n"
        f"Сверить со Студией {counts[3]}\nПодтверждено за сегодня {counts[2]}\n\nПодготовка\n{stats}{advice}",
        [[("К статьям", "articles"), ("Очередь", "jobs")], [("Обновить", "summary")]],
    )


def catalog(db: Connection, cfg: Settings, name: str, index: int) -> Screen:
    titles = {
        "articles": "Статьи",
        "images": "Изображения",
        "pubs": "Публикации · МСК",
        "jobs": "Подготовка и локальные проверки · МСК",
        "topics": "Контент-план",
        "errors": "Журнал ошибок · МСК",
    }
    menu = []
    if name == "topics":
        for t in plan(db, limit=None):
            if t["state"] in ("planned", "held"):
                mark = "Отложено" if t["state"] == "held" else t["rank"]
                menu.append((f"{mark} · {excerpt(t['title'])}", f"topic:{t['id']}:{index}"))
    elif name == "jobs":
        for job in db.execute(
            """SELECT * FROM jobs ORDER BY state='failed' DESC, state='running' DESC,
               state IN ('done','skipped'),due DESC,id DESC"""
        ):
            prefix = "Макет · " if job["kind"] == studio.JOB else ""
            menu.append(
                (
                    f"{prefix}{date(job['due'])} · {STATUS[job['state']]} · №{job['id']}",
                    f"job:{job['id']}:{index}",
                )
            )
    elif name == "errors":
        rows = db.execute("""SELECT created,component,error,repeats FROM control_errors
           UNION ALL SELECT coalesce(completed,due),'Задание '||id,error,1 FROM jobs
                             WHERE error IS NOT NULL AND error NOT IN ('Interval','MissedSlot','DailyReduced')
           UNION ALL SELECT started,provider||' · '||task,
                    outcome||CASE WHEN reason!='' THEN ' · '||reason ELSE '' END,1
                    FROM usage WHERE outcome NOT IN ('ok','reserved')
           UNION ALL SELECT due,'Рецензия '||article_id,error,1 FROM review_wait
           ORDER BY 1 DESC LIMIT 100""").fetchall()
        nav = pages((len(rows) + PAGE - 1) // PAGE, index, name)
        lines = [
            f"{date(at)} · {source}\n{kind} × {count}"
            for at, source, kind, count in rows[index * PAGE : (index + 1) * PAGE]
        ]
        return Screen(
            titles[name] + "\n\n" + ("\n\n".join(lines) or "Ошибок нет"),
            nav + [[("К заданиям", "jobs")]],
        )
    else:
        query = """SELECT a.id,coalesce(json_extract(e.draft,'$.title'),json_extract(a.draft,'$.title'),t.title) title,
          coalesce(p.state,a.state) status,p.article_id publication,coalesce(p.published,p.due) moment,
          (SELECT count(*) FROM assets WHERE article_id=a.id) images
          FROM articles a JOIN topics t ON a.topic_id=t.id LEFT JOIN publications p ON a.id=p.article_id
          LEFT JOIN editions e ON e.article_id=p.article_id AND e.version=p.version
          WHERE a.demo=? """
        if name == "pubs":
            query += " AND p.article_id IS NOT NULL ORDER BY p.published IS NOT NULL, moment IS NULL,moment,a.id"
        else:
            query += " ORDER BY a.id DESC"
        for a in db.execute(query, (cfg.demo,)):
            aid = a["id"]
            action = f"card:{aid}:{name}:{index}"
            tag = STATUS[a["status"]]
            if a["status"] == "reviewed" and a["publication"] is None:
                tag = "Ожидает локальной проверки"
            if name == "pubs":
                tag = date(a["moment"]) + " · " + tag
            elif name == "images":
                tag = f"{a['images']}/2"
                action = f"media:{aid}:{index}"
            menu.append((f"{tag} · {excerpt(a['title'], 31)}", action))
    total = (len(menu) + PAGE - 1) // PAGE
    nav = pages(total, index, name)
    body = [[b] for b in menu[index * PAGE : (index + 1) * PAGE]]
    if name == "pubs":
        nav.append([("Очередь подготовки", "jobs")])
    count = f"{index + 1} из {total} · всего {len(menu)}" if menu else "Здесь пока пусто"
    return Screen(titles[name] + "\n" + count, body + nav, "pubs" if name == "jobs" else "home")


def card(db: Connection, cfg: Settings, aid: int, back: str = "articles") -> Screen:
    a = db.execute(
        """SELECT a.*,t.title topic,t.category,t.slot FROM articles a JOIN topics t ON t.id=a.topic_id
                    WHERE a.id=? AND a.demo=?""",
        (aid, cfg.demo),
    ).fetchone()
    if not a:
        raise Blocked("Нет такой статьи")
    images = db.execute("SELECT count(*) FROM assets WHERE article_id=?", (aid,)).fetchone()[0]
    exists = db.execute("SELECT 1 FROM publications WHERE article_id=?", (aid,)).fetchone()
    row = ed.get(db, aid) if exists else None
    status = row["state"] if row else a["state"]
    text = json.loads((row or a)["draft"] or "{}")
    lines = [
        f"№{aid} · {a['category']} · {a['format']}",
        text.get("title", a["topic"]),
        f"\n{STATUS[status]} · иллюстраций {images}/2",
    ]
    actions: Rows = []
    if text:
        actions.append([("Читать", f"read:{aid}:0"), ("Изображения", f"media:{aid}:0")])
    if not row:
        if (a["slot"] or "").startswith("task-007.2-"):
            lines.append("Серия 007.2. Подготовка выпуска добавит копию в рабочую очередь.")
        if status == "reviewed":
            lines[2] = "Рецензия получена. Ожидается локальная проверка."
        if status == "accepted" and images == 2:
            actions.append([("Подготовить выпуск", f"prepare:{aid}")])
        else:
            lines.append("Для выпуска нужны принятый текст и обе иллюстрации.")
        if a["quality"]:
            lines += json.loads(a["quality"])[:3]
        return Screen("\n".join(lines), actions, back)
    rev = row["revision"]
    key = f"{aid}:{rev}"
    lines.append(f"Текст v{row['version']} · карточка {rev}")
    if row["rewrite_note"]:
        lines[2] = f"\nВ очереди на редактуру · иллюстраций {images}/2"
        lines.append(excerpt(row["rewrite_note"], 300))
    if status == "review" and control(db)["mode"] != "running":
        lines.append("Задание начнётся после запуска обработки.")
        actions.append([("К запуску", "power")])
    if row["due"]:
        lines.append("План " + date(row["due"]) + " МСК")
    if row["url"]:
        lines.append(
            f"Выход {date(row['published'])} МСК\n{row['url']}"
            if row["published"]
            else f"Проверяется после отправки\n{row['url']}"
        )
    if row["transport"] == "dzen":
        lines.append("Доставка через браузерную Студию.")
        pending_check = db.execute(
            "SELECT updated FROM studio_operations WHERE pub_key=?", (row["pub_key"],)
        ).fetchone()
        if pending_check and pending_check[0] == 0:
            lines.append("Сверка запрошена; запустите обработку, если она на паузе.")
    if status in ("changes", "rejected", "review"):
        reason = db.execute(
            "SELECT detail FROM publication_events WHERE article_id=? AND revision=?", (aid, rev)
        ).fetchone()[0]
        if reason:
            lines.append(excerpt(reason, 300))
        check = db.execute(
            """SELECT report FROM edition_reviews WHERE article_id=? AND version=?
                              ORDER BY id DESC LIMIT 1""",
            (aid, row["version"]),
        ).fetchone()
        if check:
            parsed = json.loads(check[0])
            review = parsed.get("review") or {}
            remarks = parsed["errors"] + review.get("unsupported", []) + review.get("issues", [])
            lines.extend(excerpt(str(r), 160) for r in remarks[:4])
    if status in ed.EDITABLE:
        actions.append([("Правка", f"fields:{key}")])
        if ed.can_comment(text):
            actions[-1].append(("Комментарий", f"ask:edit:{key}:comment"))
        else:
            lines.append("Для комментария используйте правку последнего абзаца.")
    if status in ed.REVIEWABLE:
        actions.append([("На рецензию", f"review:{key}")])
        if not cfg.demo and ed.remaining_rewrites(db, aid):
            actions[-1].append(("На доработку", f"ask:rewrite:{key}"))
    if status == "reviewed":
        actions.append([("Согласовать", f"ask:approve:{key}")])
    if status in studio.CHECKABLE:
        actions.append([("Проверить в макете", f"rehearsal:{key}")])
    if status in ed.EDITABLE | {"review"}:
        actions.append([("Отклонить", f"ask:reject:{key}")])
    if status in ("approved", "queued"):
        actions.append(
            [("Назначить время" if status == "approved" else "Перенести", f"ask:queue:{key}")]
        )
    if status == "queued":
        actions.append([("Снять с очереди", f"unqueue:{key}"), ("Для Студии", f"handoff:{key}")])
        if cfg.dzen_publish_enabled and not cfg.demo:
            lines.append("В назначенное время обработчик автоматически отправит статью в Дзен.")
    if status in {"uncertain", "sending"}:
        actions.append([("Сверить передачу", f"recover:{key}")])
    if status in PENDING | {"blocked"}:
        if row["transport"] == "dzen":
            lines.append("Отправка в Студию. Восстановление проверяет прежнюю операцию.")
            if status in {"processing", "studio_draft"}:
                actions.append([("Сверить отправку", f"recover:{key}")])
            if status == "studio_draft":
                actions.append([("Назначить время", f"ask:queue:{key}")])
        else:
            lines.append("Передача автору. Сверьте результат в Студии.")
            actions.append([("Скачать комплект", f"pack:{key}")])
            if not cfg.demo:
                actions.append([("Сверить со Студией", f"studio:{key}")])
    actions.append([("История", f"history:{aid}:0"), ("Обновить", f"card:{aid}")])
    return Screen("\n".join(lines), actions, back)


def rehearsal(db: Connection, cfg: Settings, aid: int, revision: int) -> Screen:
    row = studio.current(db, cfg, aid, revision)
    key = f"{aid}:{revision}"
    lines = [
        f"Локальная проверка · №{aid} · версия {row['version']}",
        "Chromium проверит текст, оформление, обе картинки и ссылки без подключения к Студии. "
        "Проверка оставляет согласование и календарь без изменений.",
        "DRY_RUN удалит временные файлы. DRAFT сохранит макет на компьютере.",
    ]
    if control(db)["mode"] == "paused":
        lines.append("Обработка на паузе. Задание дождётся запуска.")
    saved = {job["mode"]: job for job in studio.checks(db, aid, revision)}
    buttons: Rows = []
    for mode, name, action in (
        (Mode.DRY_RUN, "Проверить без сохранения", "dryrun"),
        (Mode.DRAFT, "Сохранить локальный макет", "localdraft"),
    ):
        if job := saved.get(mode):
            if file := studio.saved_preview(cfg, row, job):
                lines.append(f"Макет в папке данных на компьютере\n{file}")
            buttons.append(
                [(f"{mode} · {STATUS[job['state']]} · №{job['id']}", f"job:{job['id']}:0")]
            )
        else:
            buttons.append([(name, f"{action}:{key}")])
    buttons.append([("Обновить", f"rehearsal:{key}")])
    return Screen("\n\n".join(lines), buttons, f"card:{aid}")


def settings(db: Connection, cfg: Settings) -> Screen:
    opts = control(db)
    rev = opts["revision"]
    active = effective(db, cfg)
    links = []
    for category in SERVICES:
        try:
            target = service_url(active, category)
        except Blocked:
            target = "нужен публичный HTTPS-адрес"
        links.append(f"{category} · {excerpt(target, 100)}")
    rows: Rows = [
        [("Готовить 2", f"daily:{rev}:2"), ("Готовить 3", f"daily:{rev}:3")],
        [(f"Выпуск {n}", f"publication_daily:{rev}:{n}") for n in (1, 2, 3)],
        [
            ("Интервал подготовки", f"ask:interval:{rev}:preparation"),
            ("Интервал выпуска", f"ask:interval:{rev}:publication"),
        ],
        [
            (
                "Выключить отчёты" if opts["reports"] else "Включить отчёты",
                f"reports:{rev}:{1 - opts['reports']}",
            )
        ],
    ]
    if not cfg.demo:
        rows += [
            [(f"Ссылка · {name}", f"ask:link:{rev}:{slug}")] for name, slug in SERVICES.items()
        ]
    rows.append(
        [
            (
                "Отключить учёт конверсий в плане"
                if opts["adaptive"]
                else "Учитывать конверсии в плане",
                f"adaptive:{rev}:{1 - opts['adaptive']}",
            )
        ]
    )
    rows.append([("Провайдеры", "quota")])
    return Screen(
        f"Настройки · МСК\nПодготовка до {active.daily} в сутки · интервал {active.interval // 60} мин\n"
        f"Выпуск до {active.publication_daily} в сутки · интервал {active.publication_interval // 60} мин\n\n"
        + "\n".join(links)
        + "\n\nНовые ссылки действуют для будущих версий.",
        rows,
    )


def providers(db: Connection, cfg: Settings, now: int) -> Screen:
    opts = control(db)
    lines = [
        "Нейросети и квоты",
        "Автор · " + " → ".join(cfg.authors),
        "Рецензент · " + " → ".join(cfg.reviewers),
        "Остаток внутренних лимитов · минута / 24 ч",
    ]
    actions: Rows = []
    for q in quota(db, cfg, now):
        name = q["provider"]
        off = name in json.loads(opts["disabled"])
        label = "нет допуска" if not q["configured"] else ("отключён" if off else "разрешён")
        if q["configured"] and not off and not q["enabled"]:
            label = "заблокирован"
        lines += [
            "",
            f"{name} · {label}",
            q["model"],
            f"{q['left_minute']} / {q['left']} · токенов {q['tokens']}",
        ]
        if q["pause"]:
            lines.append("Пауза до " + date(q["pause"]))
        if q["configured"]:
            actions.append(
                [
                    (
                        ("Вернуть " if off else "Отключить ") + name,
                        f"provider:{opts['revision']}:{name}",
                    )
                ]
            )
    lines.append("\nТариф и ключи подтверждаются только локально.")
    return Screen("\n".join(lines), actions + [[("Обновить", "quota")]])


def power(db: Connection) -> Screen:
    opts = control(db)
    state = opts["mode"]
    rev = opts["revision"]
    rows: Rows = []
    if state == "emergency":
        rows.append([("Снять блокировку и оставить паузу", f"mode:{rev}:paused")])
    elif state == "paused":
        rows.append([("Запустить обработку", f"mode:{rev}:running")])
    else:
        rows.append([("Пауза", f"mode:{rev}:paused")])
    rows.append([("Аварийная остановка", "stop")])
    return Screen(
        f"Обработка · {STATUS[state]}\n\nПауза останавливает захват новых заданий. "
        "Аварийная остановка также блокирует следующие запросы к моделям. "
        "Уже отправленный запрос может завершиться. Отложенный выпуск в Студии отменяет сам автор.",
        rows,
    )
