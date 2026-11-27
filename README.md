# ИИ-агент поддержки Softline Store

Конкурсный прототип «ИИкузницы» для трека «Клиентские сценарии», задача «ИИ-агент поддержки».

[Рабочий стенд](https://aikuznica-support-demo.onrender.com/) · [Кабинет оператора](https://aikuznica-support-demo.onrender.com/operator.html) · [Контракт API](docs/CONTRACTS.md)

Пароль стенда и токен оператора передаются через материалы сдачи. При первом открытии после простоя бесплатный Render может запускаться около минуты.

## Что можно проверить

- **Клиент знает продукт.** Агент ищет название или артикул, проверяет условия лицензии и задаёт уточнения, которые влияют на выбор.
- **Клиент описывает потребность.** Агент запоминает требования, ищет варианты и подтверждает существенные условия по источникам.
- **Вопрос по справке.** Запрос «Где скачать ключи в lk.softline.ru?» возвращает инструкцию со ссылкой на статью «Ключи и дистрибутивы».
- **Передача оператору.** Кнопка доступна и до первого сообщения. После отправки в кабинете появляется заявка с тем же номером, причиной и сохранённым контекстом.

На внешнем стенде проверены поиск по справке, сохранение заявки и чтение её оператором. Подбор MDaemon по краткому названию в живом прогоне не подтвердил нужный артикул. Отправка ответа из кабинета клиенту доступна в демонстрационном режиме интерфейса.

## Архитектура

Веб-клиент обращается к FastAPI. Модель Gemma 4 26B A4B через Cloudflare Workers AI формулирует запросы к каталогу и справке. Агент проверяет структурированный ответ по найденным позициям и источникам. PostgreSQL хранит поисковые индексы, диалоги и неизменяемые снимки заявок. На стенде приложение отдаёт веб-интерфейс и API под одним HTTPS-адресом.

Каталог проверенной сборки содержит 136 040 предложений. Полный индекс справки содержит 1 939 фрагментов публичных статей. Для воспроизведения используйте каталог и файл со ссылками на справку из материалов задачи.

## Локальный запуск

Требуются Python 3.12+, Node.js 22 и PostgreSQL 17 с UTF-8. Создайте локальную базу и используйте её DSN.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r apps/api/requirements.txt
cp .env.example .env
```

В `.env` укажите `SUPPORT_DATA_DSN`, `SUPPORT_INTERNAL_API_TOKEN` и параметры модели `SUPPORT_LLM_API_KEY`, `SUPPORT_LLM_BASE_URL`, `SUPPORT_LLM_MODEL=@cf/google/gemma-4-26b-a4b-it`. Ключ и адрес API берутся из вашего аккаунта Cloudflare. Первый терминал запускает API и использует POSIX-оболочку.

```sh
set -a
. ./.env
set +a
.venv/bin/python -m scripts.data.sync_search import-catalog ./data/raw/catalog.xml.gz
.venv/bin/python -m scripts.data.sync_search import-knowledge
.venv/bin/python -m uvicorn apps.api.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Во втором терминале из корня репозитория соберите и запустите сайт.

```sh
SUPPORT_API_BASE_URL=http://127.0.0.1:8000 node apps/web/scripts/build.mjs
.venv/bin/python -m http.server 4173 --bind 127.0.0.1 --directory apps/web/dist
```

По умолчанию команда импорта справки использует краткие выдержки. Чтобы собрать полный индекс, положите файл со ссылками из материалов задачи в `data/raw/knowledge-links.docx` и выполните:

```sh
.venv/bin/python -m pip install -r scripts/knowledge/requirements.txt
.venv/bin/python scripts/knowledge/prepare_full_corpus.py
.venv/bin/python -m scripts.data.sync_search import-knowledge data/local/knowledge/full/passages.jsonl
```

Откройте `http://127.0.0.1:4173/`. Кабинет открывается по `/operator.html` с токеном оператора. Конфигурация облачной сборки находится в `render.yaml`.

## Проверки

```sh
.venv/bin/python -m unittest discover -s tests
node --test apps/web/tests/*.test.mjs
```

Интеграционные тесты очищают таблицы диалогов. Для них задайте `SUPPORT_CHAT_TEST_DSN` и `SUPPORT_DATA_TEST_DSN` на отдельную тестовую базу с загруженными каталогом и справкой.
