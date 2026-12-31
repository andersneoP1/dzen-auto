# /// script
# requires-python = ">=3.13"
# dependencies = ["reportlab==4.4.10", "fonttools", "brotli"]
# ///
"""Редактируемый оригинал DZEN_AUTO_OVERVIEW.pdf. Из корня репозитория запустите
uv run docs/context/DZEN_AUTO_OVERVIEW.py
или установите указанные выше пакеты и выполните python docs/context/DZEN_AUTO_OVERVIEW.py.
Сборка использует шрифты Onest из проекта и текст этого файла.
Графические функции адаптированы из docs/project-context, коммит 7bf86b3.
Координаты заданы в пунктах от верхнего левого угла страницы A4.
"""

from io import BytesIO
from itertools import groupby
from math import atan2, cos, sin
from pathlib import Path

from fontTools.ttLib import TTFont as WebFont
from fontTools.varLib.instancer import instantiateVariableFont
from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

HERE = Path(__file__).resolve().parent
REPO = "https://github.com/andersneoP1/dzen-auto"
W, H = A4
L, R = 37, W - 37
WIDTH = R - L
INK, BODY, MUTED = "#111A30", "#303D56", "#516079"
BLUE, TEAL, WHITE = "#204BEE", "#007667", "#FFFFFF"
PALE, MINT, LINE, SOFT = "#EDF2FF", "#E1F7F1", "#D7E0EF", "#F5F7FB"
REG, BOLD = 440, 680
COVERAGE: dict[str, set[int]] = {}
pdf: Canvas


def fonts() -> None:
    for subset in ("latin", "cyr"):
        path = HERE.parents[1] / "dzen/web/static" / f"{subset}.woff2"
        web = WebFont(path, recalcTimestamp=False)
        COVERAGE[subset] = set(web.getBestCmap())
        for weight in (REG, BOLD):
            instance = instantiateVariableFont(web, {"wght": weight})
            instance.flavor = None
            # ReportLab различает встроенные начертания по имени PostScript.
            for record in instance["name"].names:
                if record.nameID == 6:
                    record.string = f"Onest-{subset}-{weight}".encode(record.getEncoding())
            memory = BytesIO()
            instance.save(memory)
            memory.seek(0)
            pdfmetrics.registerFont(TTFont(f"{subset}{weight}", memory))


def face(char: str) -> str:
    for name, codes in COVERAGE.items():
        if ord(char) in codes:
            return name
    raise ValueError(f"Нет глифа {char!r}")


def runs(s: str, size: float, weight: int) -> list[tuple[str, str, float]]:
    result = []
    for subset, group in groupby(s, face):
        font = f"{subset}{weight}"
        part = "".join(group)
        result.append((font, part, pdfmetrics.stringWidth(part, font, size)))
    return result


def length(s: str, size: float, weight: int = REG) -> float:
    return sum(w for _, _, w in runs(s, size, weight))


def label(
    x: float,
    y: float,
    s: str,
    size: float = 10,
    color: str = INK,
    weight: int = REG,
    align: str = "left",
    limit: float = WIDTH,
) -> None:
    parts = runs(s, size, weight)
    width = sum(w for _, _, w in parts)
    x -= width * {"left": 0, "center": 0.5, "right": 1}[align]
    if width > limit + 0.1 or x + width > R + 0.5 or x < L - 0.5:
        raise ValueError(f"Ширина {width:.1f} при x={x:.1f}, лимит {limit:.1f}: {s}")
    pdf.setFillColor(HexColor(color))
    for font, part, w in parts:
        pdf.setFont(font, size)
        pdf.drawString(x, H - y, part)
        x += w


def para(
    x: float,
    y: float,
    width: float,
    s: str,
    size: float = 10.4,
    leading: float = 14.5,
    lines: int = 4,
    color: str = BODY,
) -> None:
    out: list[str] = []
    row = ""
    for word in s.replace("~", "\u00a0").split(" "):
        trial = (row + " " + word).strip()
        if length(trial, size) > width:
            out.append(row)
            row = word
        else:
            row = trial
    out.append(row)
    if len(out) > lines:
        raise ValueError(f"Лишняя строка при y={y}: {out}")
    for i, line in enumerate(out):
        label(x, y + i * leading, line, size, color, limit=width)


def box(x: float, y: float, w: float, h: float, fill: str, r: float = 8, border: str = "") -> None:
    pdf.setFillColor(HexColor(fill))
    pdf.setStrokeColor(HexColor(border or fill))
    pdf.setLineWidth(0.7)
    pdf.roundRect(x, H - y - h, w, h, r, fill=1, stroke=int(bool(border)))


def line(x: float, y: float, u: float, v: float, color: str = LINE, width: float = 0.75) -> None:
    pdf.setStrokeColor(HexColor(color))
    pdf.setLineWidth(width)
    pdf.line(x, H - y, u, H - v)


def dot(x: float, y: float, r: float, c: str) -> None:
    pdf.setFillColor(HexColor(c))
    pdf.circle(x, H - y, r, fill=1, stroke=0)


def arrow(x: float, y: float, u: float, v: float, c: str = BLUE) -> None:
    line(x, y, u, v, c, 1.15)
    angle = atan2(v - y, u - x)
    for a in (angle - 0.53, angle + 0.53):
        line(u, v, u - 5 * cos(a), v - 5 * sin(a), c, 1.15)


def link(x: float, y: float, w: float, h: float, url: str) -> None:
    pdf.linkURL(url, (x, H - y - h, x + w, H - y), relative=0, thickness=0)


def mark() -> None:
    # Знак из dzen/web/static/mark.svg.
    pdf.saveState()
    pdf.translate(L + 2, H - 26)
    pdf.transform(0.56, 0, -0.109, -0.56, 0, 0)
    pdf.setFillColor(HexColor(BLUE))
    p = pdf.beginPath()
    p.moveTo(4, 3)
    p.lineTo(20, 3)
    p.curveTo(42.54, 3, 42.54, 37, 20, 37)
    p.lineTo(4, 37)
    p.lineTo(4, 29)
    p.lineTo(20, 29)
    p.curveTo(32, 29, 32, 11, 20, 11)
    p.lineTo(4, 11)
    p.close()
    p.moveTo(1, 16)
    p.lineTo(19, 16)
    p.curveTo(24.33, 16, 24.33, 24, 19, 24)
    p.lineTo(1, 24)
    p.close()
    pdf.drawPath(p, stroke=0, fill=1)
    pdf.restoreState()


def page(n: int, section: str, title: str, source: str, path: str) -> None:
    pdf.setLineCap(1)
    pdf.setLineJoin(1)
    pdf.bookmarkPage(f"p{n}")
    pdf.addOutlineEntry(section, f"p{n}")
    mark()
    label(67, 42, "Dzen Auto", 13.1, INK, BOLD)
    label(R, 41, section.upper(), 8.7, BLUE, BOLD, "right")
    line(L, 57, R, 57)
    label(L, 100, title, 29, INK, BOLD)
    line(L, 793, R, 793)
    label(L, 812, source, 8.35, MUTED)
    link(L, 800, length(source, 8.35), 16, REPO + "/blob/" + path)
    label(R - 58, 812, "31.12.2026", 8.35, MUTED, REG, "right")
    label(R, 812, f"0{n} / 03", 9, BLUE, BOLD, "right")


def icon(x: float, y: float, i: int, c: str) -> None:
    def stroke(a: float, b: float, d: float, e: float) -> None:
        line(x + a, y + b, x + d, y + e, c, 1.35)

    pdf.setStrokeColor(HexColor(c))
    pdf.setLineWidth(1.35)
    if i == 0:
        pdf.circle(x + 6, H - y - 6, 5.1, fill=0)
        stroke(10, 10, 15, 15)
    elif i == 1:
        for j in (2, 7, 12):
            dot(x + 1, y + j, 1.25, c)
            stroke(5, j, 15 if j != 12 else 11, j)
    elif i == 2:
        stroke(1, 14, 2, 10)
        stroke(2, 10, 12, 0)
        stroke(12, 0, 15, 3)
        stroke(15, 3, 5, 13)
        stroke(5, 13, 1, 14)
        stroke(9, 3, 12, 6)
        stroke(9, 14, 15, 14)
    elif i == 3:
        pdf.circle(x + 7.5, H - y - 7.5, 7, fill=0)
        stroke(4, 7, 7, 10)
        stroke(7, 10, 11, 5)
    elif i == 4:
        pdf.roundRect(x, H - y - 14, 16, 13, 2, fill=0)
        dot(x + 5, y + 5, 1.35, c)
        stroke(2, 13, 9, 7)
        stroke(9, 7, 15, 12)
    else:
        for j in (0, 5, 10):
            stroke(0, j + 2, 7.5, j + 5)
            stroke(7.5, j + 5, 15, j + 2)
        stroke(0, 2, 7.5, -1)
        stroke(7.5, -1, 15, 2)


def qr(x: float, y: float, side: float) -> None:
    code = QRCode(None, QRErrorCorrectLevel.M)
    code.addData(REPO)
    code.make()
    n = code.getModuleCount()
    step = side / (n + 8)
    box(x, y, side, side, WHITE, 6)
    pdf.setFillColor(HexColor(INK))
    for row in range(n):
        for col in range(n):
            if code.isDark(row, col):
                pdf.rect(
                    x + (4 + col) * step,
                    H - y - (5 + row) * step,
                    step + 0.06,
                    step + 0.06,
                    stroke=0,
                    fill=1,
                )
    link(x, y, side, side, REPO)


BASE = "checkpoint-014-partial/"
GREEN, YELLOW, RED = "#008357", "#A26000", "#C43842"
GOOD, WARN, STOP = "#E6F8F0", "#FFF3CC", "#FDEBEC"
GRAY, SKY = "#8697B7", "#DCE6FF"


def symbol(x: float, y: float, i: int, color: str) -> None:
    if i < 3 or i in (4, 5):
        icon(x, y, {4: 3, 5: 4}.get(i, i), color)
        return

    def segment(a: float, b: float, d: float, e: float) -> None:
        line(x + a, y + b, x + d, y + e, color, 1.4)

    pdf.setStrokeColor(HexColor(color))
    pdf.setLineWidth(1.35)
    if i == 3:
        for j, width in enumerate((13, 9, 15, 7)):
            segment(0, j * 4 + 1, width, j * 4 + 1)
    if i == 6:
        arrow(x + 7.5, y + 10, x + 7.5, y - 1, color)
        for a, b, d, e in [(0, 9, 0, 14), (0, 14, 15, 14), (15, 14, 15, 9)]:
            segment(a, b, d, e)
    if i == 7:
        pdf.roundRect(x, H - y - 14, 16, 13, 2, fill=0)
        segment(0, 5, 16, 5)
        dot(x + 3, y + 3, 0.65, color)
        dot(x + 5, y + 3, 0.65, color)
    if i == 8:
        pdf.roundRect(x, H - y - 14, 16, 12, 2, fill=0)
        segment(1, 3, 8, 9)
        segment(8, 9, 15, 3)
    if i == 9:
        for j, h in enumerate((5, 10, 14)):
            box(x + 6 * j, y + 14 - h, 3, h, color, 0.9)


def goal() -> None:
    page(
        1,
        "Целевая архитектура",
        "От вопроса читателя до заявки",
        "Dzen Auto    /    Цель проекта и редакционная политика",
        BASE + "docs/editorial.md",
    )
    para(
        L,
        129,
        WIDTH,
        "Dzen Auto — программа для подготовки авторских статей в~Дзене на~домашнем ПК. Через разборы задач по~настройке CRM, онлайн-записи и~автоматизации владелец хочет привлекать клиентов на~действующий сайт услуг.",
        11.6,
        16.3,
        3,
    )
    for i, (name, small) in enumerate(
        [
            ("2–3 статьи", "цель на каждый день"),
            ("0 рублей", "дополнительных затрат"),
            ("Telegram", "управление редакцией"),
        ]
    ):
        x = L + i * 177
        box(x, 185, WIDTH - 354, 64, PALE if i == 0 else SOFT, 9)
        label(x + 12, 213, name, 17.3, BLUE if i == 0 else INK, BOLD)
        label(x + 12, 234, small, 9.45, BODY, limit=146)
    label(L, 286, "Как должен работать полный цикл", 16.3, INK, BOLD)
    label(R, 285, "ЦЕЛЬ", 8.5, BLUE, BOLD, "right")
    box(L, 301, WIDTH, 246, SOFT, 12)
    tasks = [
        ("Поиск тем", "Вопросы", "читателей"),
        ("Исследование", "Источники", "и цитаты"),
        ("Генерация", "План и текст", "статьи"),
        ("Humanizer RU", "Подсказки", "по стилю"),
        ("Фактчекинг", "Цифры", "и контекст"),
        ("Иллюстрации", "Обложка", "и второй кадр"),
        ("Автопубликация", "В Дзен после", "согласования"),
        ("Сайт услуг", "Переход", "с меткой UTM"),
        ("Заявки", "Обращения", "к специалисту"),
        ("Аналитика", "Спрос по", "темам статей"),
    ]
    step = 102.4
    for i, (title, a, b) in enumerate(tasks):
        j = i if i < 5 else 9 - i
        x, y = L + 12 + j * step, 314 if i < 5 else 428
        tone = BLUE if i < 6 else TEAL
        box(x, y, 87.5, 90, WHITE, 7, LINE)
        symbol(x + 9, y + 10, i, tone)
        label(x + 78, y + 21, f"{i + 1:02d}", 8.2, tone, BOLD, "right")
        label(x + 43.75, y + 44, title, 9.05, INK, BOLD, "center", 85)
        label(x + 43.75, y + 62, a, 9, BODY, REG, "center", 83)
        label(x + 43.75, y + 74, b, 9, BODY, REG, "center", 83)
        if j < 4:
            if i < 5:
                arrow(x + 90, y + 45, x + 100, y + 45, BLUE)
            else:
                arrow(x + 100, y + 45, x + 90, y + 45, TEAL)
    arrow(R - 56, 407, R - 56, 425, BLUE)
    label(
        L + 14,
        537,
        "По обращениям читателей владелец видит, какие темы стоит развивать.",
        9.35,
        TEAL,
        BOLD,
    )
    label(L, 584, "Зачем автоматизировать подготовку", 16, INK, BOLD)
    para(
        L,
        609,
        WIDTH,
        "Предприниматель видит заявку на~телефоне, но~в~системе учёта клиентов (CRM) её нет. Статья помогает проверить путь заявки от~формы до~менеджера. Если нужна настройка, читатель может перейти к~описанию услуги и~обратиться за~помощью.",
        10.75,
        15,
        3,
    )
    para(
        L,
        665,
        WIDTH,
        "Сбор источников, поиск повторов и~подготовка двух иллюстраций нужны для~каждой статьи. Программа берёт эти операции на~себя. Автору остаётся время проверить советы на~практике, добавить свой опыт и~принять решение о~выпуске.",
        10.75,
        15,
        3,
    )
    box(L, 717, WIDTH, 57, PALE, 9)
    label(L + 13, 740, "Сейчас", 10.9, BLUE, BOLD)
    para(
        L + 143,
        739,
        WIDTH - 155,
        "Программа собирает комплект на~ПК. Автор переносит его в~Студию вручную. Автопубликация пока заблокирована.",
        10,
        14,
        2,
    )
    pdf.showPage()


def table(
    top: float,
    widths: list[float],
    names: list[str],
    rows: list[tuple[str, ...]],
    height: float,
    size: float,
) -> None:
    box(L, top, WIDTH, 23, PALE, 5)
    x = L
    for w, title in zip(widths, names, strict=True):
        label(x + 9, top + 15.2, title, 9.1, BLUE, BOLD, limit=w - 14)
        x += w
    for k, row in enumerate(rows):
        y = top + 23 + k * height
        x = L
        if k % 2:
            box(L, y, WIDTH, height, SOFT, 0)
        for col, (w, cell) in enumerate(zip(widths, row, strict=True)):
            parts = cell.split("|")
            for j, text in enumerate(parts):
                base = y + height / 2 + size * 0.34 + (j - (len(parts) - 1) / 2) * (size + 3)
                label(
                    x + 9,
                    base,
                    text,
                    size,
                    INK if col == 0 else BODY,
                    BOLD if col == 0 else REG,
                    limit=w - 13,
                )
            x += w
        line(L, y + height, R, y + height, LINE, 0.45)


def implementation() -> None:
    page(
        2,
        "Реализация    /    TASK-014",
        "Что работает сейчас",
        "checkpoint-014-partial    /    9d1c6c4    /    Испытания в Chromium",
        BASE + "docs/STUDIO.md",
    )
    for x, c, s in [
        (L, GREEN, "Проверено"),
        (L + 115, YELLOW, "Частично или на имитации"),
        (L + 330, RED, "Нет или заблокировано"),
    ]:
        dot(x + 4, 124, 3.8, c)
        label(x + 14, 127, s, 9.1, BODY, BOLD)
    nodes = [
        ("Поиск и план", "Ленты и очередь", 0),
        ("Черновик", "Облачный автор", 0),
        ("Рецензия", "Проверки версий", 0),
        ("Иллюстрации", "Два кадра к тексту", 0),
        ("Аналитика", "Учебные визиты", 1),
        ("Студия Дзена", "Проверен вход", 1),
        ("Передача", "5 файлов на ПК", 0),
        ("Автор", "Допуск версии", 0),
    ]
    xs = [L + i * 134 for i in range(4)]
    for i, (name, detail, status) in enumerate(nodes):
        j = i % 4
        x, y = xs[j], 143 if i < 4 else 208
        color = (GREEN, YELLOW, RED)[status]
        box(x, y, WIDTH - 402, 47, (GOOD, WARN, STOP)[status], 7)
        dot(x + 11, y + 15, 2.9, color)
        label(x + 19, y + 18, name, 9.8, INK, BOLD, limit=97)
        label(x + 9, y + 35, detail, 8.85, BODY, limit=103)
        if j < 3:
            if i < 4:
                arrow(x + 122, y + 23, x + 131, y + 23, GRAY)
            else:
                arrow(x + 131, y + 23, x + 122, y + 23, GRAY)
    arrow(R - 59.5, 193, R - 59.5, 205, GRAY)
    box(L, 265, WIDTH, 39, SOFT, 6)
    for x, c, name, sub in [
        (L, GREEN, "Playwright", "локальный макет"),
        (L + 185, YELLOW, "Telegram", "тестовый транспорт"),
    ]:
        dot(x + 12, 284, 3.1, c)
        label(x + 21, 281, name, 9.35, INK, BOLD)
        label(x + 21, 294, sub, 8.85, BODY)
    line(L + 169, 274, L + 169, 295, LINE)
    line(L + 353, 274, L + 353, 295, LINE)
    box(L + 353, 265, WIDTH - 353, 39, STOP, 6)
    dot(L + 365, 284, 3.1, RED)
    label(L + 374, 281, "Автопубликация", 9.35, INK, BOLD)
    label(L + 374, 294, "режим PUBLISH закрыт", 8.85, BODY)
    label(L, 334, "Из чего собрана система", 15.3, INK, BOLD)
    table(
        346,
        [211, WIDTH - 211],
        ["Технологии", "Назначение"],
        [
            (
                "Python 3.13 · SQLite · Aiogram 3",
                "Очередь, история решений и личный пульт Telegram",
            ),
            (
                "HTTPX · feedparser · Beautiful Soup",
                "Чтение лент и извлечение текста из открытых страниц",
            ),
            (
                "pymorphy3 · RapidFuzz · MiniLM",
                "Сравнение слов и тем. MiniLM опциональна, через ONNX",
            ),
            ("Gemini · OpenRouter · Groq", "Автор, независимый рецензент и резерв обеих ролей"),
            ("Ollama · Qwen 3.5", "Вопросы к теме и локальная проверка сюжета кадров"),
            ("Humanizer RU · LanguageTool", "Поиск клише и ошибок. LanguageTool включают локально"),
            (
                "Cloudflare Workers AI · FLUX · Pillow",
                "Генерация изображений в облаке и подготовка WebP",
            ),
            ("Jinja2 · Playwright · Chromium", "Предпросмотр, ввод и повторное открытие макета"),
        ],
        21.5,
        9.2,
    )
    label(L, 570, "Результаты испытаний", 15.3, INK, BOLD)
    label(R, 569, "007.2   /   011   /   013   /   014", 8.45, BLUE, BOLD, "right")
    box(L, 584, WIDTH, 85, SOFT, 8)
    label(L + 11, 601, "Сравнение 007.2", 9.95, INK, BOLD)
    label(L + 155, 601, "Тексты", 8.6, MUTED, BOLD)
    label(L + 215, 601, "Решения", 8.6, MUTED, BOLD)
    for i, (provider, a, b) in enumerate([("Gemini", 3, 4), ("OpenRouter", 2, 4), ("Groq", 1, 3)]):
        y = 620 + 18 * i
        label(L + 11, y, provider, 9.3, BODY)
        for x, value, count in [(L + 155, a, 3), (L + 215, b, 4)]:
            for n in range(count):
                box(x + n * 6.2, y - 7, 4.7, 7.5, BLUE if n < value else "#D3DCEB", 1)
            label(x + 29, y, f"{value}/{count}", 8.5, INK, BOLD)
    line(L + 280, 595, L + 280, 658, LINE)
    para(
        L + 293,
        602,
        WIDTH - 304,
        "Реальные ответы моделей. Слева — сколько текстов удалось разобрать. Справа — сколько раз модель верно оценила контрольный фрагмент. Оценка редактора дана отдельно на~странице 3.",
        9.05,
        12.85,
        5,
    )
    for i, (name, c, s) in enumerate(
        [
            (
                "Реальные серии",
                TEAL,
                "007.2 — 5 статей после правок, 10 выдержек и 10 кадров. В серии 013 все три текста остались без допуска и иллюстраций.",
            ),
            (
                "Симуляция 011",
                YELLOW,
                "За 30 виртуальных дней — 60 передач, 300 визитов, 60 целевых. Данных о реальных заявках нет.",
            ),
            (
                "Тесты 014",
                BLUE,
                "На Windows прошло 313 тестов с MiniLM. Без весов прошли 312, один тест пропущен.",
            ),
        ]
    ):
        y = 690 + i * 34
        label(L, y, name, 9.55, c, BOLD)
        para(L + 114, y, WIDTH - 114, s, 9.5, 12.4, 2)
    pdf.showPage()


def blockers() -> None:
    page(
        3,
        "Ограничения и план",
        "Что мешает автопубликации",
        "Основания решения    /    Правила Дзена и варианты подключения",
        BASE + "docs/DZEN_PUBLISHING.md",
    )
    box(L, 119, WIDTH, 81, PALE, 9)
    label(L + 13, 142, "Вход в Студию подтверждён. Настоящий черновик не создан.", 12.3, BLUE, BOLD)
    para(
        L + 13,
        163,
        WIDTH - 26,
        "DzenPublisher проверил в~локальном Chromium одну статью из~007.2. После сохранения и~перезагрузки совпали 21~блок, два изображения, три ссылки и~четыре метки UTM. Адрес услуги был учебным. Редактор статьи в~канале не~открывали.",
        9.95,
        13.4,
        3,
    )
    table(
        218,
        [125, 181, WIDTH - 306],
        ["Проблема", "Причина", "Возможное решение"],
        [
            (
                "Запись в Дзен",
                "В TASK-014 не подтверждён|бесплатный публичный API|для длинной статьи.",
                "Уточнить у площадки доступные|методы, права канала и лимиты.|Пока переносить вручную.",
            ),
            (
                "Playwright",
                "Нет подтверждения, что Дзен|разрешает автоматический|ввод статьи через браузер.",
                "Запросить подтверждение именно|для создания и чтения черновика.|До ответа оставить макет.",
            ),
            (
                "Бесплатные квоты",
                "В серии 013 провайдеры|ограничивали запросы (429)|и обрывали ответы.",
                "Суммировать расход по двум базам.|После паузы продолжить с той же|версии без платного резерва.",
            ),
            (
                "Качество статей",
                "Оценка серии 007.2 — 5,8/10.|Повторяются начала и советы.|Не всегда ясна цена ошибки.",
                "Для трёх пар статей сравнить ход|рассуждения, примеры и выводы.|Привлечь независимого читателя.",
            ),
            (
                "Вклад автора",
                "Почти полностью машинный|текст рискует нарушить|правила Дзена о спаме.",
                "Добавить экспертный разбор,|сверить факты, права и ссылки.|Согласовать конкретную версию.",
            ),
            (
                "Данные о заявках",
                "Пробная ссылка не вела на сайт|услуг. Визиты в симуляции|заданы тестом.",
                "Согласовать адрес и цели. После|выхода сверять переходы по UTM|с подтверждёнными заявками.",
            ),
        ],
        50,
        9.12,
    )
    label(L, 575, "Порядок следующих шагов", 15.6, INK, BOLD)
    for i, (name, desc) in enumerate(
        [
            ("Завершить 013", "Разобрать возвраты, получить три допуска и шесть иллюстраций."),
            ("Уточнить условия", "Согласовать с Дзеном способ записи и границы разрешения."),
            (
                "Проверить черновик",
                "С разрешения площадки и владельца сверить ID, вёрстку и отсутствие дублей.",
            ),
            ("Проверить выпуск", "После отдельного допуска сверить дату, публичный URL и метки."),
        ]
    ):
        y = 600 + i * 25
        if i < 3:
            line(L + 8, y + 3, L + 8, y + 17, "#B8CAFF", 1.3)
        dot(L + 8, y - 3, 7.5, BLUE)
        label(L + 8, y - 0.15, str(i + 1), 8.35, WHITE, BOLD, "center")
        label(L + 24, y, name, 9.55, INK, BOLD)
        label(L + 157, y, desc, 9.25, BODY, limit=WIDTH - 157)
    box(L, 701, WIDTH, 77, SOFT, 10)
    label(L + 14, 722, "Код и документация на GitHub", 11.4, INK, BOLD)
    label(L + 14, 743, REPO, 10.8, BLUE, BOLD)
    link(L + 14, 728, length(REPO, 10.8, BOLD), 19, REPO)
    label(
        L + 14,
        762,
        "main   54f4f91   /   007.2       ·       feature/dzen-playwright   9d1c6c4   /   014 PARTIAL",
        8.8,
        BODY,
    )
    link(L + 14, 750, 390, 16, REPO + "/tree/checkpoint-014-partial")
    qr(R - 77, 705, 69)
    pdf.showPage()


if __name__ == "__main__":
    fonts()
    pdf = Canvas(
        str(HERE / "DZEN_AUTO_OVERVIEW.pdf"), pagesize=A4, invariant=True, pageCompression=1
    )
    pdf.setDateFormatter(lambda *_: "D:20261231")
    pdf.setCreator("Dzen Auto")
    pdf.setAuthor("Dzen Auto")
    pdf.setTitle("Dzen Auto · Архитектура и результаты TASK-014")
    pdf.setSubject("Срез на 31.12.2026 по Москве · checkpoint-014-partial · 9d1c6c4")
    goal()
    implementation()
    blockers()
    pdf.save()
