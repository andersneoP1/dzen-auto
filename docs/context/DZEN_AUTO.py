# /// script
# requires-python = ">=3.13"
# dependencies = ["reportlab==4.4.10", "fonttools", "brotli"]
# ///
"""Редактируемый оригинал DZEN_AUTO.pdf. Из корня репозитория запустите
uv run docs/context/DZEN_AUTO.py
или установите указанные выше пакеты и выполните python docs/context/DZEN_AUTO.py.
Сборка использует только шрифты Onest из проекта и текст этого файла.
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


def architecture() -> None:
    page(
        1,
        "Идея и архитектура",
        "От темы до заявки",
        "Основа · main / 007.2     ·     Схема подготовки статьи",
        "54f4f9195c36a5e7fa9276f6c8b6bb458aaf819c/dzen/pipeline.py",
    )
    para(
        L,
        129,
        WIDTH,
        "Покупатель отправил форму, но~в~системе учёта клиентов (CRM) заявки нет. Где она пропала? В~одной из~статей Dzen Auto читатель отправляет тестовую заявку и~по~шагам проверяет её путь от~кнопки на~сайте до~задачи менеджера.",
        11.6,
        16.3,
        3,
    )
    para(
        L,
        190,
        WIDTH,
        "Такой разбор помогает предпринимателю понять, нужна ли ему настройка интеграции. Чтобы регулярно выпускать статьи о~CRM, онлайн-записи и~автоматизации, в~Dzen Auto собрали локальную редакцию для Дзена. Она ищет темы, готовит текст и~сверяет факты с~источниками.",
        10.6,
        15.2,
        3,
    )
    label(L, 267, "Как устроена редакция", 17.1, INK, BOLD)
    label(R, 266, "ЯДРО   /   007.2", 8.5, BLUE, BOLD, "right")
    box(L, 282, WIDTH, 260, SOFT, 13)
    nodes = [
        ("Источники", "RSS, Atom, открытые", "страницы и справка"),
        ("План тем", "Задача читателя,", "свежесть и повторы"),
        ("Черновик", "Вопросы от Qwen,", "текст из облака"),
        ("Проверка", "Вторая модель,", "цитаты и расчёты"),
        ("Иллюстрации", "Обложка и кадр", "для текста"),
        ("Комплект", "Статья в JSON, два", "WebP и ссылка с UTM"),
    ]
    xs = [L + 14, L + 14 + 173, L + 14 + 346]
    for i, (name, first, second) in enumerate(nodes):
        x = xs[i if i < 3 else 5 - i]
        y = 296 if i < 3 else 398
        color = BLUE if i != 5 else TEAL
        box(x, y, 147, 81, WHITE, 8, LINE)
        icon(x + 11, y + 10, i, color)
        label(x + 136, y + 22, f"0{i + 1}", 8.3, color, BOLD, "right")
        label(x + 11, y + 41, name, 11.1, INK, BOLD)
        for j, s in enumerate((first, second)):
            label(x + 11, y + 56 + j * 12.2, s, 9.3, BODY, limit=126)
    for x in xs[:2]:
        arrow(x + 152, 336, x + 168, 336)
        arrow(x + 168, 438, x + 152, 438)
    arrow(xs[2] + 73.5, 381, xs[2] + 73.5, 394)
    box(L + 14, 492, WIDTH - 28, 36, PALE, 6)
    label(64, 514, "SQLite", 10.6, BLUE, BOLD)
    line(112, 501, 112, 519, "#C2CEED")
    label(124, 514, "Очередь, расписание, версии текстов, проверки, учёт кадров и квот", 9.6, BODY)
    label(L, 579, "Что происходит после подготовки", 16, INK, BOLD)
    for j, (name, detail) in enumerate(
        [
            ("Автор", "Проверяет источники и~права, добавляет свой разбор и~примеры."),
            (
                "Студия Дзена",
                "Автор переносит текст и~кадры, проверяет вёрстку и~публикует статью.",
            ),
            ("Сайт услуг", "Читатель переходит по~ссылке с~UTM и~может оставить заявку."),
        ]
    ):
        x = L + 179 * j
        dot(x + 4, 603, 3.8, TEAL)
        if j < 2:
            arrow(x + 15, 603, x + 164, 603, "#67B3A7")
        label(x, 624, name, 11.4, INK, BOLD)
        para(x, 642, 162, detail, 9.9, 13.8, 4)
    box(L, 711, WIDTH, 62, PALE, 9)
    label(L + 15, 735, "2–3 статьи в сутки", 12.5, BLUE, BOLD)
    label(L + 15, 754, "Цель без доплат за генерацию", 9.3, BODY)
    line(219, 724, 219, 760, "#C3D0F3")
    para(
        235,
        737,
        304,
        "Если квота исчерпана или нет второго кадра, задание ждёт. Готовый комплект остаётся у~автора до~ручной публикации.",
        9.7,
        13,
        2,
    )
    pdf.showPage()


def technology() -> None:
    page(
        2,
        "Технологии и процесс",
        "Как проверяют черновик",
        "Реализация · quality.py     ·     Правила проверки и доработки",
        "54f4f9195c36a5e7fa9276f6c8b6bb458aaf819c/docs/quality.md",
    )
    para(
        L,
        127,
        WIDTH,
        "Допустим, администратор тратит по~три минуты на~каждую из~12 записей. Программа проверит итог в~36 минут. Автору предстоит выяснить, сколько из~них действительно удастся сэкономить.",
        10.8,
        15.2,
        3,
    )
    box(L, 168, WIDTH, 25, PALE, 5)
    for x, s in [(47, "Компонент"), (147, "Технологии"), (346, "Назначение")]:
        label(x, 184, s, 9, BLUE, BOLD)
    rows = [
        ("Ядро", "Python 3.13, SQLite / WAL", "Очередь, версии и квоты"),
        ("Источники", "HTTPX, feedparser, Beautiful Soup", "Чтение лент и очистка HTML"),
        ("Семантика", "pymorphy3, RapidFuzz, MiniLM*", "Морфология и поиск близких тем"),
        ("Стиль", "Humanizer RU, LanguageTool*", "Сигналы для редактора"),
        ("Комплект", "Pillow, Jinja2", "WebP и локальный просмотр"),
        ("Пульт в 011", "Aiogram 3, Telegram", "Согласование, правки и пауза"),
    ]
    for j, (a, b, c) in enumerate(rows):
        y = 210 + 23 * j
        label(47, y, a, 9.3, INK, BOLD, limit=96)
        label(147, y, b, 9.3, BODY, limit=192)
        label(346, y, c, 9.3, BODY, limit=205)
        line(L, y + 7, R, y + 7)
    label(
        L,
        349,
        "* MiniLM через ONNX Runtime и локальный сервер LanguageTool подключаются по желанию.",
        8.65,
        MUTED,
    )
    label(L, 381, "От запроса до рецензии", 16, INK, BOLD)
    label(R, 380, "КАНДИДАТ НА СЛИЯНИЕ   /   011", 8.2, BLUE, BOLD, "right")
    box(L, 394, WIDTH, 191, SOFT, 10)
    lanes = [99, 227, 361, 496]
    for j, (x, s) in enumerate(
        zip(lanes, ["SQLite", "Обработчик", "Gemini", "OpenRouter"], strict=True)
    ):
        box(x - 49, 405, 98, 22, WHITE if j < 2 else PALE, 5, LINE if j < 2 else "")
        label(x, 419.5, s, 9.5, INK if j < 2 else BLUE, BOLD, "center")
        pdf.setDash(2.5, 3)
        line(x, 429, x, 572, "#ACBBD2")
        pdf.setDash()
    for j, (a, b, s) in enumerate(
        [
            (0, 1, "Тема и источники"),
            (1, 0, "Резерв квоты"),
            (1, 2, "Запрос текста"),
            (2, 1, "Черновик"),
            (1, 0, "Резерв квоты"),
            (1, 3, "Текст и выдержки для проверки"),
            (3, 1, "Рецензия и замечания"),
            (1, 0, "Версия и решение"),
        ]
    ):
        y = 444 + j * 18
        x, u = lanes[a], lanes[b]
        color = TEAL if 0 in (a, b) else BLUE
        arrow(x, y, u, y, color)
        dot(x, y, 1.9, color)
        if abs(a - b) > 1:
            box((x + u) / 2 - 79, y - 13, 158, 11, SOFT, 0)
        label((x + u) / 2, y - 4, s, 8.35, BODY, REG, "center", abs(x - u) - 8)
    for x, title, copy in [
        (
            L,
            "Текст и факты",
            "Qwen через Ollama предлагает вопросы. В~011 Gemini обычно пишет, OpenRouter рецензирует, Groq служит резервом. Для~рецензии нужны другая модель и~другой провайдер.",
        ),
        (
            307,
            "Стиль и повторы",
            "Humanizer RU отмечает фрагменты для правки. Словарь и~леммы помогают найти повторы в~архиве. MiniLM сравнивает смысл по~векторам. Цитаты сверяют с~сохранённым источником.",
        ),
        (
            L,
            "Два облачных кадра",
            "После допуска текста Workers AI создаёт кадры через FLUX. Возможен ручной импорт из~ImageGen. Проверяются происхождение, сходство и~целостность. Qwen сверяет сюжет серии.",
        ),
        (
            307,
            "Расписание и управление",
            "В~main планировщик ставит задачи на~09:00 и~14:00 по~Москве. Можно добавить 18:00. В~011 у~выпуска свой календарь. Владелец управляет очередью в~личном чате с~ботом.",
        ),
    ]:
        y = 606 if title in ("Текст и факты", "Стиль и повторы") else 698
        label(x, y, title, 11, INK, BOLD)
        para(x, y + 16, 251, copy, 9.4, 12.6, 5)
    pdf.showPage()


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


def results() -> None:
    page(
        3,
        "Результаты и развитие",
        "Что показали испытания",
        "Источники · отчёты серий 007.2 и 013     ·     Проверки 011",
        "a87c10f5ee5ba63d56a18f143d3b685dd18f1e67/docs/INTEGRATION_REPORT.md",
    )
    para(
        L,
        127,
        WIDTH,
        "В~версии 007 программа собирала веб-журнал. В~007.1 от~отдельного сайта отказались, чтобы сосредоточиться на~статьях для Дзена. В~007.2 к~тексту приложили источники, иллюстрации и~отчёт о~проверках. Так автор получил первую серию для вычитки.",
        10.7,
        14.8,
        3,
    )
    for j, (value, detail) in enumerate(
        [
            ("5 статей", "приняты после правок"),
            ("10 кадров", "прошли проверку"),
            ("10 выдержек", "сверены с источниками"),
        ]
    ):
        x = L + 177 * j
        box(x, 179, WIDTH - 354, 62, PALE, 8)
        label(x + 12, 205, value, 16.9, BLUE, BOLD)
        label(x + 12, 225, detail, 9.2, BODY)
    label(L, 273, "Сравнение облачных моделей", 16, INK, BOLD)
    label(R, 272, "РЕАЛЬНЫЕ ЗАПРОСЫ   /   007.2", 8.2, BLUE, BOLD, "right")
    para(
        L,
        293,
        WIDTH,
        "Каждый сервис получил три задания на~текст и~одну рецензию с~четырьмя контрольными решениями. В~этом сравнении Groq отвечал быстрее всех, но~программа смогла разобрать лишь один текст из~трёх.",
        9.7,
        13.4,
        3,
    )
    for x, s in [
        (L, "Сервис"),
        (153, "Разобрано текстов"),
        (310, "Верных решений"),
        (443, "Медиана ответа"),
    ]:
        label(x, 339, s, 8.9, MUTED, BOLD)
    line(L, 347, R, 347)
    for j, (service, t, r, time, n) in enumerate(
        [
            ("Gemini", 3, 4, "7,02 с", 3),
            ("OpenRouter", 2, 4, "39,74 с", 2),
            ("Groq", 1, 3, "4,76 с", 3),
        ]
    ):
        y = 365 + 26 * j
        label(L, y, service, 10.1, INK, BOLD)
        for x, v, m, c in [(153, t, 3, BLUE), (310, r, 4, TEAL)]:
            for k in range(m):
                box(x + k * 16, y - 7, 13, 6.6, c if k < v else "#E1E7F1", 1.6)
            label(x + 16 * m + 7, y, f"{v} из {m}", 9.5, BODY)
        label(443, y, time, 10, INK, BOLD)
        label(R - 3, y, f"n = {n}", 9.1, MUTED, REG, "right")
        line(L, y + 8, R, y + 8)
    para(
        L,
        442,
        WIDTH,
        "n показывает число известных замеров времени написания, включая ответы с~ошибкой формата. Для~серии рекомендованы Gemini и~OpenRouter. На~практике три черновика из~пяти написал Groq.",
        9.15,
        12.7,
        2,
        MUTED,
    )
    label(L, 489, "Что уже проверено", 15.5, INK, BOLD)
    for j, (tag, copy) in enumerate(
        [
            (
                "main  /  007.2",
                "С~локальной MiniLM прошли все 120 тестов. При повторном запуске демо совпали три JSON и~шесть WebP. Демо работает без сети.",
            ),
            (
                "011  /  кандидат",
                "На~Windows прошли 239 тестов. За~30 виртуальных суток программа передала автору 60 комплектов в~симуляции с~подставными ответами Telegram и~HTTP. В~Дзен материалы не~отправляли.",
            ),
            (
                "013  /  PARTIAL",
                "Новая редактура проверяет цену ошибки и~аргументы против покупки. В~контрольной серии есть три черновика. Пока ни~один не~принят, запросов на~иллюстрации не~было.",
            ),
        ]
    ):
        y = 512 + j * 45
        label(L, y, tag, 9.7, TEAL if j < 2 else "#A35410", BOLD)
        para(153, y, 405, copy, 9.55, 12.4, 3)
    para(
        L,
        657,
        WIDTH,
        "Дальше нужно разобрать ошибки формата и~ограничения квот, завершить три статьи и~сравнить их попарно с~007.2. До~слияния с~main требуется независимая вычитка. Данных о~реальных заявках пока нет.",
        9.85,
        13.4,
        3,
    )
    box(L, 701, WIDTH, 80, PALE, 9)
    label(L + 14, 722, "Как подключиться", 12, INK, BOLD)
    para(
        L + 14,
        738,
        407,
        "Клонируйте репозиторий. В~окружении Python 3.13 установите зависимости из~requirements.txt и~выполните python -m dzen demo.",
        9.35,
        12.5,
        2,
    )
    url = REPO.removeprefix("https://")
    label(L + 14, 769, url, 9.5, BLUE, BOLD)
    link(L + 14, 758, length(url, 9.5, BOLD), 15, REPO)
    qr(R - 76, 706, 70)
    pdf.showPage()


def main() -> None:
    global pdf
    fonts()
    pdf = Canvas(
        str(HERE / "DZEN_AUTO.pdf"),
        pagesize=A4,
        invariant=1,
        lang="ru-RU",
        initialFontName=f"latin{REG}",
        pageCompression=1,
    )
    pdf.setTitle("Dzen Auto | От темы до заявки")
    pdf.setAuthor("Dzen Auto")
    pdf.setCreator("Dzen Auto")
    pdf.setSubject("Архитектура, редакционный процесс и результаты проверок")
    architecture()
    technology()
    results()
    pdf.save()


if __name__ == "__main__":
    main()
