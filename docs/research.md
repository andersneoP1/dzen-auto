# Исследование площадок и инструментов

Снимок на 30 декабря 2026 года по часам машины. Перед включением любого провайдера заново проверьте доступность страны, условия использования данных, лицензию и тариф в консоли. Примерные квоты ниже нужны для планирования. Их нельзя использовать как гарантию нулевого счёта.

## Окружение

Windows, Python 3.10 как системный по умолчанию, также 3.13.5 с SQLite 3.49.1 и 3.14. Выбран 3.13 в отдельном окружении. Git 2.54, Java 21, RTX 3060 Ti с 8192 МиБ, Ollama 0.40.26 и qwen3.5:9b-q4_K_M (6,6 ГБ). Модель уже установлена. Память под контекст и служебные буферы ограничена, поэтому вспомогательные запросы выполняются по одному. В переменных среды не обнаружены ключи трёх текстовых API. Рабочий сайт изолирован.

## Нулевой бюджет

| Направление | Основание выбора и ограничения |
|---|---|
| [Gemini API](https://ai.google.dev/gemini-api/docs/pricing) | gemini-3.1-flash-lite, generateContent. Только проект Free без подключённого [биллинга](https://ai.google.dev/gemini-api/docs/billing). На бесплатном уровне учитывайте возможное использование данных поставщиком. |
| [OpenRouter](https://openrouter.ai/collections/free-models) | openrouter/free маршрутизирует только к бесплатным моделям. Для :free указаны 20 запросов в минуту и 50 в день без покупки кредитов. Дополнительно ограничиваем [цену маршрута](https://openrouter.ai/docs/guides/routing/provider-selection). |
| [Groq](https://console.groq.com/docs/rate-limits) | Для openai/gpt-oss-20b таблица Free указывает 10 запросов в минуту и 100 в сутки. Отдельно ограничены токены. Только организация Free. |
| [Ollama](https://docs.ollama.com/api/chat) | Локальный HTTP, явный тег Qwen, без облачных моделей. Подготовка тезисов, без авторства. |
| [Codex](https://github.com/openai/codex/blob/main/codex-rs/skills/src/assets/samples/imagegen/SKILL.md) | У установленного CLI 0.171.0 признак image_generation имеет статус stable. Приоритет у встроенного инструмента в сессии с подпиской. Бесплатный безусловный REST-доступ к нему для внешнего процесса не установлен. Отдельный [OpenAI API](https://developers.openai.com/api/docs/guides/image-generation) не включаем. |
| [Workers AI](https://developers.cloudflare.com/workers-ai/platform/pricing/) | Бесплатное выделение 10 000 нейронов в день общее для аккаунта. На платном плане возможно списание сверх лимита. Кандидат — [FLUX.1 schnell](https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/), [Apache 2.0 для весов](https://huggingface.co/black-forest-labs/FLUX.1-schnell). Права на конкретное изображение проверяются отдельно. |
| [Pexels](https://www.pexels.com/license/) и [Unsplash](https://help.unsplash.com/en/articles/2511245-unsplash-api-guidelines) | Права на лица, бренды и условия API требуют проверки. У Unsplash есть требования к прямым ссылкам и атрибуции. Автоматический импорт стоков отключён. |
| [Cloudflare Pages](https://developers.cloudflare.com/pages/platform/limits/) | Статический экспорт для [Direct Upload](https://developers.cloudflare.com/pages/get-started/direct-upload/), без функций. Учитывать отдельный лимит загрузки через панель. [GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits) не выбраны из-за ограничений коммерческого применения. |
| [Дзен](https://dzen.ru/help) | Открытый API записи статей и условия для конкретного канала подтвердить не удалось. [Вторичный источник](https://prozen.ru/a/5751) описывает модерацию подключения сайта по RSS. Обычная RSS 2.0 блога не означает допуска. Перепроверить правила в Студии перед будущей интеграцией. |

## Отбор библиотек

Фиксация версий в requirements.txt. По метаданным дистрибутивов и репозиториям [HTTPX](https://github.com/encode/httpx) и [Jinja](https://github.com/pallets/jinja) используют BSD-3-Clause, [feedparser](https://github.com/kurtmckee/feedparser) — BSD-2-Clause, Beautiful Soup — MIT, [Pillow](https://github.com/python-pillow/Pillow) — MIT-CMU. [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz) и [pymorphy3](https://github.com/no-plagiarism/pymorphy3) под MIT подходят для локального сравнения русских фраз. Учтите отдельно условия первичных данных [OpenCorpora](https://opencorpora.org/) при перераспространении словарей. Сами словари не поставляются в Git.

[Humanizer RU](https://github.com/comol/Humanizer_RU) и [Vale](https://github.com/vale-cli/vale) под MIT дают стилистические правила. Встроенные детерминированные правила проще запускать на Windows и проверять в CI. [LanguageTool](https://github.com/languagetool-org/languagetool) с ядром LGPL допускает собственный сервер. Публичный сервер не предназначен для конвейера. [Sentence Transformers](https://github.com/huggingface/sentence-transformers) требует выбора весов с отдельной лицензией и загрузки модели. Начинаем с морфологии и сходства фраз, учитываем пропуск перефразировок. Право на исходные статьи не переходит при чтении RSS. Храним минимум материала локально, публикуем ссылки и самостоятельные инструкции.
