# Выбор инструментов и условия бесплатного режима

Сверка на 30 декабря 2026 года. Перед включением любого провайдера перепроверьте доступность страны, условия обработки данных, лицензию и статус аккаунта в консоли. Облачные тарифы могут измениться. Встроенные лимиты проекта указаны [отдельно](providers.md).

| Направление | Основание и границы использования |
|---|---|
| [Gemini API](https://ai.google.dev/gemini-api/docs/pricing) | gemini-3.1-flash-lite, generateContent. Только проект Free без подключённого [биллинга](https://ai.google.dev/gemini-api/docs/billing). Учитывайте возможное использование данных поставщиком |
| [OpenRouter](https://openrouter.ai/docs/guides/routing/routers/free-router) | openrouter/free выбирает из бесплатных моделей. Дополнительный [предел цены маршрута](https://openrouter.ai/docs/guides/routing/provider-selection) задаёт нули. Конкретная модель может меняться |
| [Groq](https://console.groq.com/docs/rate-limits) | Для openai/gpt-oss-20b таблица Free указывает 10 запросов в минуту и 100 в сутки. Отдельно ограничены токены. Только организация Free |
| [Ollama](https://docs.ollama.com/api/chat) | Локальный HTTP и явный тег Qwen для вопросов и сверки одного кадра за запрос |
| [Codex](https://developers.openai.com/codex/) | Встроенная облачная генерация изображений в доступной включённой квоте с ручным импортом. Бесплатный REST-доступ к подписке со стороны фонового процесса **UNVERIFIED**. Отдельный платный API не используется |
| [Workers AI](https://developers.cloudflare.com/workers-ai/platform/pricing/) | Бесплатные 10 000 нейронов в день общие для аккаунта. На платном плане возможны списания. Для [FLUX.1 schnell](https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/) права на конкретное изображение проверяются отдельно |
| [Дзен](DZEN_PUBLISHING.md) | Исследованы Студия, API, партнёрские программы, автоматизация редактора, синхробот и правила для авторов |

## Локальные компоненты

[HTTPX](https://github.com/encode/httpx) отвечает за сеть, [feedparser](https://github.com/kurtmckee/feedparser) и Beautiful Soup за открытые ленты и документы. [Pillow](https://github.com/python-pillow/Pillow) оптимизирует изображения без локального синтеза. [Jinja](https://github.com/pallets/jinja) с экранированием требуется только для локального просмотра.

[pymorphy3](https://github.com/no-plagiarism/pymorphy3), [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz) и опциональная многоязычная модель применяются для [поиска повторов](topics.md). При перераспространении словарей учитывайте условия [OpenCorpora](https://opencorpora.org/). Веса и словари в Git не включены. Сравнение Humanizer RU, Vale и собственных правил приведено в [описании проверки качества](quality.md). Для [LanguageTool](https://github.com/languagetool-org/languagetool) нужен отдельный локальный сервер.

Версии зафиксированы в [основном](../requirements.txt) и [дополнительном](../requirements-semantic.txt) списках зависимостей. Доступ к публикациям через RSS не передаёт права на их содержимое. Сохраняйте только необходимые выдержки, сверяйте оригиналы и пишите самостоятельные инструкции.
