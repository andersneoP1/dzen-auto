"""Обработчики экрана не зависят от транспорта и не вызывают модели."""

import json
from sqlite3 import Connection

from ..automation import editions as ed
from ..automation import releases as rel
from ..automation import studio
from ..automation.adapters import editor_text
from ..automation.settings import control, effective, setting
from ..config import SERVICES, Settings
from ..editorial import MAX_SECTION_STEPS, MAX_SECTIONS, article
from ..queue import Blocked, retry
from ..studio import Mode
from . import views as ui
from .views import STATUS, Rows, Screen, date, excerpt

PROMPTS = {
    "interval": "Введите минимальный интервал в минутах от 1 до 1440.",
    "rewrite": "Что доработать? До 500 знаков. Текст и задание получит облачный редактор. Используйте только публичные сведения. Затем новую версию проверит другая модель.",
    "approve": "Проверьте текст, источники, иллюстрации и ссылку. Опишите личный вклад и проверку. Ответ согласует эту версию.",
    "reject": "Укажите причину отклонения материала.",
    "edit": "Пришлите новый текст одним сообщением до 600 знаков. Только публичные данные. После правок нужна новая рецензия.",
    "queue": "Пришлите время в формате ГГГГ-ММ-ДД ЧЧ:ММ по Москве или «сейчас» для ближайшей передачи автору. Перенос в Студию выполняет автор.",
    "link": "Пришлите публичный HTTPS-адрес услуги без персональных параметров и ключей.",
    "published": "Сверьте статус «Опубликовано», текст, изображения и ссылку в Студии. Пришлите фактическое время по Москве и публичный URL через пробел.\nГГГГ-ММ-ДД ЧЧ:ММ https://dzen.ru/a/…",
    "scheduled": "Сверьте отложенный материал в Студии. Пришлите ГГГГ-ММ-ДД ЧЧ:ММ по Москве.",
}


def field_list(db: Connection, aid: int, rev: int, page: int) -> Screen:
    row = ed.get(db, aid)
    ed.expect(row, rev, ed.EDITABLE)
    draft = json.loads(row["draft"])
    fields = [("title", "Заголовок"), ("description", "Анонс"), ("cta", "Текст ссылки")]
    for i, section in enumerate(draft["sections"], 1):
        fields.append((f"{i}.0", f"Подзаголовок {i}"))
        fields.extend(
            (f"{i}.{j}", f"{i}.{j} · {excerpt(s)}") for j, s in enumerate(section["steps"], 1)
        )
    rows = [
        [(name, f"ask:edit:{aid}:{rev}:{key}")] for key, name in fields[page * 6 : page * 6 + 6]
    ]
    rows += ui.pages((len(fields) + 5) // 6, page, f"fields:{aid}:{rev}")
    rows.append([("Применить новую ссылку", f"refresh:{aid}:{rev}")])
    return Screen(
        "Что изменить в статье?\nПравка снимет прежнее согласование и расписание.",
        rows,
        f"card:{aid}",
    )


def prompt(db: Connection, action: str, cfg: Settings | None = None) -> Screen:
    kind, first, second, *args = action.split(":")
    label = PROMPTS[kind]
    if kind in ("link", "interval"):
        if int(first) != control(db)["revision"]:
            raise Blocked("Настройки изменились. Обновите меню")
        if kind == "interval":
            label = {"preparation": "Подготовка", "publication": "Выпуск"}[second] + " · " + label
        back = "settings"
    else:
        aid = int(first)
        row = ed.get(db, aid)
        if int(second) != row["revision"]:
            raise Blocked("Устаревшая карточка")
        states = {
            "approve": {"reviewed"},
            "reject": ed.EDITABLE | {"review"},
            "rewrite": ed.REVIEWABLE,
            "edit": ed.EDITABLE,
            "queue": {"approved", "queued"},
            "scheduled": rel.PENDING | {"blocked"},
            "published": rel.PENDING | {"blocked"},
        }
        if kind == "queue" and (row["transport"] == "dzen" or cfg and cfg.dzen_publish_enabled):
            if row["transport"] == "dzen":
                states[kind] |= {"studio_draft"}
            label = (
                "Пришлите ГГГГ-ММ-ДД ЧЧ:ММ по Москве или «сейчас». "
                "При включённой автопубликации обработчик отправит статью в Дзен."
            )
        ed.expect(row, int(second), states[kind])
        if kind in ("published", "scheduled") and (
            row["demo"] or row["adapter"] != "manual" or row["transport"] != "local"
        ):
            raise Blocked("Сверка доступна только при ручной передаче в рабочем режиме")
        if kind == "rewrite" and (row["demo"] or not ed.remaining_rewrites(db, aid)):
            raise Blocked("Облачная доработка недоступна")
        back = f"card:{aid}"
        label = f"№{aid} · версия {row['version']}\n\n" + label
        if kind == "edit":
            field = args[0]
            text = json.loads(row["draft"])
            if field == "comment":
                if not ed.can_comment(text):
                    raise Blocked("Для комментария нет места. Отредактируйте последний абзац")
                label += "\nЭкспертный комментарий войдёт в конец последнего раздела."
            elif field in ("title", "description", "cta"):
                label += "\n\n" + text[field]
            else:
                i, j = map(int, field.split("."))
                if not 1 <= i <= min(MAX_SECTIONS, len(text["sections"])) or not 0 <= j <= min(
                    MAX_SECTION_STEPS, len(text["sections"][i - 1]["steps"])
                ):
                    raise Blocked("Нет такого блока")
                section = text["sections"][i - 1]
                label += "\n\n" + (section["heading"] if not j else section["steps"][j - 1])
    return Screen(
        label + "\n\nВвод действует 10 минут.",
        [[("Отменить ввод", back)]],
        back=back,
        prompt=action,
    )


def submit(db: Connection, base: Settings, action: str, text: str, now: int) -> Screen:
    cfg = effective(db, base)
    kind, first, second, *params = action.split(":")
    if kind == "interval" and second in ("preparation", "publication"):
        setting(db, base, int(first), second + "_interval", text.strip())
        return ui.settings(db, base)
    if kind == "link":
        categories = {slug: key for key, slug in SERVICES.items()}
        setting(db, base, int(first), categories[second], text)
        return ui.settings(db, base)
    aid, rev = int(first), int(second)
    if kind == "edit":
        row = ed.get(db, aid)
        draft = ed.revised(json.loads(row["draft"]), params[0], text)
        ed.edit_draft(db, cfg, aid, rev, draft, at=now)
    elif kind == "rewrite":
        ed.request_rewrite(db, aid, rev, text, at=now)
    elif kind in ("approve", "reject"):
        ed.decide(db, cfg, aid, rev, kind == "approve", text, at=now)
    elif kind == "queue":
        rel.schedule_release(db, cfg, aid, rev, rel.parse_target(text, now), at=now)
    elif kind in ("published", "scheduled"):
        link = ""
        if kind == "published":
            try:
                text, link = text.strip().rsplit(maxsplit=1)
            except ValueError:
                raise Blocked("Укажите дату, время и ссылку") from None
        rel.verify_studio(
            db, cfg, aid, rev, kind, checked=True, url=link, moment=rel.parse_date(text), at=now
        )
    else:
        raise Blocked("Неизвестный ввод")
    return ui.card(db, cfg, aid)


def read(db: Connection, cfg: Settings, aid: int, index: int) -> Screen:
    if db.execute("SELECT 1 FROM publications WHERE article_id=?", (aid,)).fetchone():
        text = editor_text(ed.package(db, cfg, ed.get(db, aid)))
    else:
        source = article(db, aid)
        if source["demo"] != cfg.demo or not source["draft"]:
            raise Blocked("Нет текста")
        draft = json.loads(source["draft"])
        text = "\n\n".join(
            [
                draft["title"],
                draft["description"],
                *(part for sec in draft["sections"] for part in (sec["heading"], *sec["steps"])),
                *(ref["quote"] + " " + ref["url"] for ref in draft["evidence"]),
                draft["cta"],
            ]
        )
    return ui.segment(text, index, f"read:{aid}", f"card:{aid}")


def media(db: Connection, cfg: Settings, aid: int, index: int) -> Screen:
    if article(db, aid)["demo"] != cfg.demo:
        raise Blocked("Недоступная статья")
    lines = [f"Изображения · №{aid}"]
    actions: Rows = []
    for row in db.execute("SELECT * FROM assets WHERE article_id=? ORDER BY role", (aid,)):
        label = "Обложка" if row["role"] == "cover" else "Иллюстрация"
        lines.extend(["", label, row["alt"], f"{row['width']} × {row['height']} · {row['origin']}"])
        actions.append([(f"Показать · {label}", f"picture:{aid}:{row['role']}:{index}")])
    if not actions:
        lines.append("Пока нет иллюстраций. Проверьте задания для облачного импорта.")
    actions.append([("К статье", f"card:{aid}:images:{index}")])
    return Screen("\n".join(lines), actions, f"images:{index}")


def job(db: Connection, job_id: int, index: int) -> Screen:
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise Blocked("Нет задания")
    actions: Rows = []
    if row["state"] == "failed":
        actions.append(
            [("Повторить после исправления", f"retry:{job_id}:{row['attempts']}:{row['due']}")]
        )
    label = ""
    if row["kind"] == studio.JOB:
        payload = json.loads(row["payload"])
        label = f"Макет на компьютере · {payload['mode']} · без отправки в Дзен\n"
        if row["state"] == "failed":
            label += (
                "Сверьте версию статьи и файлы макета. "
                "Проверьте установку Chromium через studio_check.bat.\n"
            )
        actions.append([("К статье", f"card:{payload['id']}")])
    scheduled = row["due"] if row["kind"] == studio.JOB else row["scheduled"]
    return Screen(
        f"{label}Задание №{job_id} · {STATUS[row['state']]}\n"
        f"План {date(scheduled)} МСК\nДоступно {date(row['due'])} МСК\n"
        f"Попыток {row['attempts']}\nПричина · {row['error'] or '—'}",
        actions,
        f"jobs:{index}",
    )


def topic(db: Connection, tid: int, index: int) -> Screen:
    row = db.execute("SELECT * FROM topics WHERE id=?", (tid,)).fetchone()
    if not row or row["state"] not in ("planned", "held"):
        raise Blocked("Тема уже назначена")
    title = "Вернуть в план" if row["state"] == "held" else "Отложить тему"
    return Screen(
        f"{row['title']}\n{row['category']} · {STATUS[row['state']]}",
        [[(title, f"hold:{tid}:{row['state']}:{index}")]],
        f"topics:{index}",
    )


def route(db: Connection, base: Settings, action: str, now: int) -> Screen:
    cfg = effective(db, base)
    cmd, *args = action.split(":")
    if cmd == "home":
        return ui.home(db, base)
    if cmd == "summary":
        return ui.summary(db, cfg, now)
    if cmd in ("articles", "images", "pubs", "topics", "jobs", "errors"):
        return ui.catalog(db, cfg, cmd, int(args[0]) if args else 0)
    if cmd in ("stats", "detail"):
        from .notifications import detail_screen, report_screen

        period = args[0] if args else "day"
        previous = len(args) > 1 and args[1] == "1"
        if cmd == "detail":
            return detail_screen(db, cfg, period, now, previous, args[2], int(args[3]))
        return report_screen(db, cfg, period, now, previous)
    if cmd == "quota":
        return ui.providers(db, base, now)
    if cmd == "power":
        return ui.power(db)
    if cmd == "settings":
        return ui.settings(db, base)
    if cmd == "stop":
        setting(db, base, control(db)["revision"], "mode", "emergency")
        return ui.power(db)
    if cmd in ("daily", "publication_daily", "reports", "mode", "provider", "adaptive"):
        setting(db, base, int(args[0]), cmd, args[1])
        return route(db, base, {"mode": "power", "provider": "quota"}.get(cmd, "settings"), now)
    if cmd == "ask":
        return prompt(db, ":".join(args), cfg)
    aid = int(args[0])
    if cmd == "topic":
        return topic(db, aid, int(args[1]))
    if cmd == "hold":
        if args[1] not in ("held", "planned"):
            raise Blocked("Сверьте план")
        state = "held" if args[1] == "planned" else "planned"
        with db:
            if not db.execute(
                "UPDATE topics SET state=? WHERE id=? AND state=? AND slot IS NULL",
                (state, aid, args[1]),
            ).rowcount:
                raise Blocked("Тема изменилась")
        return topic(db, aid, int(args[2]))
    if cmd == "job":
        return job(db, aid, int(args[1]))
    if cmd == "retry":
        retry(db, aid, now, expected=(int(args[1]), int(args[2])))
        return job(db, aid, 0)
    if cmd == "card":
        return ui.card(db, cfg, aid, ":".join(args[1:]) or "articles")
    if cmd == "prepare":
        ed.prepare(db, cfg, aid, at=now)
        return ui.card(db, cfg, aid)
    if cmd == "read":
        return read(db, cfg, aid, int(args[1]))
    if cmd == "history":
        text = "\n".join(
            f"{date(r['at'])} · v{r['version']} · {STATUS[r['state']]} {r['detail']}"
            for r in db.execute(
                "SELECT * FROM publication_events WHERE article_id=? ORDER BY id DESC", (aid,)
            )
        )
        return ui.segment(text, int(args[1]), f"history:{aid}", f"card:{aid}")
    if cmd == "media":
        return media(db, cfg, aid, int(args[1]))
    if cmd == "picture":
        result = media(db, cfg, aid, int(args[2]))
        result.photo = (aid, args[1])
        return result
    rev = int(args[1])
    if cmd in ("rehearsal", "dryrun", "localdraft"):
        if cmd != "rehearsal":
            local = cmd == "localdraft"
            studio.plan(
                db,
                cfg,
                aid,
                rev,
                Mode.DRAFT if local else Mode.DRY_RUN,
                local_editor=local,
                due=now,
                now=now,
            )
        return ui.rehearsal(db, cfg, aid, rev)
    if cmd == "fields":
        return field_list(db, aid, rev, int(args[2]) if len(args) > 2 else 0)
    if cmd == "refresh":
        ed.edit_draft(
            db, cfg, aid, rev, json.loads(ed.get(db, aid)["draft"]), at=now, refresh_link=True
        )
    elif cmd == "review":
        ed.request_review(db, aid, rev, at=now)
    elif cmd == "unqueue":
        rel.schedule_release(db, cfg, aid, rev, None, at=now)
    elif cmd == "handoff":
        if control(db)["mode"] == "emergency":
            raise Blocked("Сначала снимите аварийную блокировку")
        rel.dispatch(db, cfg, aid, rev, at=now)
    elif cmd == "recover":
        if ed.get(db, aid)["transport"] == "dzen":
            rel.request_recovery(db, cfg, aid, rev)
        else:
            rel.reconcile(db, cfg, aid, rev, at=now)
    elif cmd == "pack":
        ed.expect(ed.get(db, aid), rev, rel.PENDING | {"blocked"})
        result = ui.card(db, cfg, aid)
        result.document = aid
        return result
    elif cmd == "studio":
        row = ed.get(db, aid)
        ed.expect(row, rev, rel.PENDING | {"blocked"})
        if cfg.demo or row["demo"] or row["adapter"] != "manual" or row["transport"] != "local":
            raise Blocked("Сверка доступна только при ручной передаче в рабочем режиме")
        return Screen(
            "Подтверждаю сверку материала в Студии. Какой статус указан?",
            [
                [
                    ("Черновик", f"confirm:{aid}:{rev}:studio_draft"),
                    ("В обработке", f"confirm:{aid}:{rev}:processing"),
                ],
                [
                    ("Отложен", f"ask:scheduled:{aid}:{rev}"),
                    ("Заблокирован", f"confirm:{aid}:{rev}:blocked"),
                ],
                [("Опубликован", f"ask:published:{aid}:{rev}")],
            ],
            f"card:{aid}",
        )
    elif cmd == "confirm":
        rel.verify_studio(db, cfg, aid, rev, args[2], checked=True, at=now)
    else:
        raise Blocked("Неизвестная команда")
    return ui.card(db, cfg, aid)
