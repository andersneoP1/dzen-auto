"""Полностью синтетические данные для проверки маршрутов. Не образцы для публикации."""

from base64 import b64encode
from io import BytesIO
from random import Random

from PIL import Image

# Комбинации разных слов нужны именно для проверки истории, без отключения поиска повторов.
OBJECTS = (
    "акт договор раздел отчёт канал черновик архив заказ номер журнал фильтр проект"
    " список маршрут код шаблон статус ответ запрос протокол счёт возврат резерв срок"
    " справочник файл пакет план адрес прайс баланс результат период контакт этап график"
    " каталог расчёт документ тип уровень способ пример отдел переход сценарий процесс"
    " формат кабинет элемент продукт запросник склад отделение поле сообщение окно"
    " событие назначение напоминание подтверждение разрешение основание предложение"
).split()
CONTEXT = (
    "доставки приёмки отгрузки выгрузки разбора продаж снабжения обмена покупки поддержки"
    " возврата проверки согласования исполнения обслуживания склада импорта экспорта"
    " оплаты записи отмены переноса филиала сметы контракта поставки расписания заказа"
    " бронирования блокировки сортировки обмена смены визита запроса отгрузки консультации"
    " заявки архивации подписки настройки регистрации рассылки контроля доступа"
    " редактирования подбора обращения переноса утверждения замены закупки упаковки"
    " оповещения обучения подключения приёма брони звонка аренды ремонта"
).split()
ACTIONS = (
    "Откройте Сопоставьте Проверьте Запишите Сравните Сохраните Уточните Повторите"
    " Подготовьте Согласуйте Выберите Укажите Добавьте Сверьте Обсудите Опишите"
    " Пересмотрите Изучите Зафиксируйте Найдите Утвердите Просмотрите Восстановите"
    " Скопируйте Перечитайте Запросите Обновите Выгрузите"
).split()


def copy_fixture(i: int) -> dict:
    rng = Random(i)
    nouns = rng.sample(OBJECTS, 25)
    terms = rng.sample(CONTEXT, 25)
    verbs = rng.sample(ACTIONS, 25)
    titles = [f"{noun} для {context}" for noun, context in zip(nouns, terms, strict=True)]

    def phrase(j: int) -> str:
        return f"{verbs[j]} {titles[j]}"

    title = f"{phrase(0)} в CRM при разборе {terms[1]}"
    quote = f"Проверьте {titles[2]} в CRM перед началом учебной смены."
    fixture = {
        "title": title,
        "description": (
            f"{phrase(3)} вместе с дежурным сотрудником. "
            f"Если возникнет вопрос, проверьте {titles[4]}."
        ),
        "sections": [
            {
                "heading": phrase(j),
                "steps": [
                    f"{titles[k].capitalize()} в примере. Затем {verbs[k].lower()} {titles[(k + 7) % 25]}."
                    for k in range(j + 1, j + 5)
                ],
            }
            for j in (5, 10, 15, 20)
        ],
        "cta": f"{phrase(1)} и обсудите порядок проверки с коллегой.",
        "evidence": [{"url": f"https://example.org/training/{i}", "quote": quote}],
    }

    # Одни и те же 16 абзацев в трёх разных композициях.
    sections = fixture["sections"]
    if i % 3 == 1:
        for index in (0, 1):
            sections[index]["steps"].extend(sections[-1]["steps"][index * 2 : index * 2 + 2])
        sections.pop()
    elif i % 3 == 2:
        sections.append({"heading": phrase(12), "steps": sections[0]["steps"][2:]})
        sections[0]["steps"] = sections[0]["steps"][:2]
    return fixture


def feed(draft: dict) -> bytes:
    item = draft["evidence"][0]
    return (
        '<rss version="2.0"><channel><title>Учебная лента</title><item>'
        f"<title>{draft['title']}</title><link>{item['url']}</link>"
        f"<description>{item['quote']} Сверьте итог вместе с коллегой.</description>"
        "</item></channel></rss>"
    ).encode()


def tile(n: int) -> str:
    """Уникальные матрицы яркостей для обычной проверки хеша и размера WebP."""
    cells = Image.frombytes("L", (9, 8), Random(n).randbytes(72))
    with BytesIO() as data:
        cells.resize((540, 360), Image.Resampling.NEAREST).save(data, format="PNG")
        return b64encode(data.getvalue()).decode("ascii")
