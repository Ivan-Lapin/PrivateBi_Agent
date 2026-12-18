# PrivateBI Agent — MVP

Веб-приложение для вопросов к данным на русском языке: локальная LLM формирует SQL-кандидат, backend проверяет его AST-валидатором и выполняет только безопасные запросы чтения (PostgreSQL заказчика или импортированные наборы CSV/XLSX в DuckDB), после чего показывает ответ, таблицу, график, фактически выполненный SQL и использованные правила базы знаний.

## Состав репозитория

privatebi-agent/
├── docker-compose.yml # appdb (PostgreSQL 16) + backend (FastAPI) + frontend (nginx, порт PBI_HTTP_PORT)
├── .env.example # пример конфигурации без секретов
├── backend/ # FastAPI: app/, alembic/, tests/, Dockerfile, requirements.txt
├── frontend/ # React + Vite + Recharts; Dockerfile (node → nginx)
├── acceptance/ # тестовый набор Query Accuracy и скрипт замера (qa_cases.json, run_qa.py)
├── scripts/ # backup.sh, restore.sh, build_wheels.sh
├── demo/ # демо-база sales (demo.sql), файлы для проверки импорта, примеры БЗ
└── README.md

## Требования

- Docker Desktop 4.30+ (Engine 24+, Compose v2)
- 8 ГБ RAM минимум, 16 ГБ рекомендуется (Ollama + модель 7B ≈ 5 ГБ)
- Свободный порт `PBI_HTTP_PORT` (по умолчанию 8090)
- Браузеры (desktop): Chrome 120+, Edge 120+, Firefox 120+, Safari 17+
- PostgreSQL-источник: версии 14–16; учётная запись только на чтение (`GRANT CONNECT / USAGE / SELECT`)

## Быстрый старт

```bash
cp .env.example .env
# впишите PBI_SECRET_KEY (openssl rand -hex 32) и PBI_DB_PASSWORD (openssl rand -base64 24 | tr -d '/+=')
docker compose up -d --build
curl -s http://localhost:8090/api/health
```

Откройте localhost — при первом запуске приложение попросит создать администратора (пароль ≥ 10 символов, заглавные и строчные буквы, цифра).

Порядок первичной настройки (UC-01):

Создать администратора, войти.
«Пользователи и роли» — создать аналитика и бизнес-пользователей.
«Настройки модели и системы» — указать LLM endpoint и модель, «Проверить соединение».
Там же — проверить лимиты.
«Источники данных» — создать подключение PostgreSQL, «Проверить подключение», «Сохранить», «Обновить схему», включить нужные схемы/объекты.
Локальная LLM (Ollama)

```bash
brew install ollama          # macOS; на Linux — скрипт с ollama.com
ollama serve &
ollama pull qwen2.5-coder:7b
```

В приложении: провайдер Ollama, Base URL http://host.docker.internal:11434, модель qwen2.5-coder:7b. Если контейнер не видит Ollama — разрешите ей слушать все интерфейсы: OLLAMA_HOST=0.0.0.0 ollama serve, либо укажите IP машины.

vLLM — тот же OpenAI-совместимый endpoint http://<host>:8000/v1; ключ доступа (если нужен) хранится зашифрованным и в API не возвращается.

Демо-стенд

```bash
docker run -d --name demo-pg -e POSTGRES_PASSWORD=demo -e POSTGRES_DB=demo -p 5433:5432 postgres:16-alpine
docker network connect privatebi-agent_pbi_net demo-pg
docker exec -i demo-pg psql -U postgres -d demo -v ON_ERROR_STOP=1 < demo/demo.sql
```

Подключение в UI: хост demo-pg, порт 5432, БД demo, пользователь bi_reader, пароль bi_reader_pass, SSL disable.

Тесты

```bash
docker compose exec backend pytest -q     # 95 тестов
```

Покрытие: аутентификация и роли, пользователи, источники PostgreSQL (проверка, интроспекция, diff), импорт CSV/XLSX (лимиты, отчёт об ошибках, формулы), база знаний (валидация, версии, импорт/экспорт), SQL-безопасность (AST-валидатор, allowlist, обходы), выполнение SQL (таймаут, усечение, очередь), LLM-контур (повтор генерации, clarify/refuse, правила), чаты (история, контекст, правка SQL, экспорт), админ-API (аудит, настройки, статус).

Роли и права
Роль Права
Администратор заказчика (admin) всё: пользователи, источники, LLM, лимиты, БЗ, импорт, чаты, SQL, журнал
Аналитик (analyst) чаты, SQL (в т.ч. правка), импорт наборов, база знаний
Бизнес-пользователь (business) чаты, просмотр источников/наборов/БЗ, экспорт своих результатов; правка SQL — если включено business_can_edit_sql
Поддержка PrivateBI (support) просмотр журнала и технического статуса
Лимиты (по умолчанию, меняются в «Настройки модели и системы»)
Параметр Значение
Размер файла импорта 50 МБ
Строк в наборе 200 000
Столбцов 100
Листов XLSX 10
Суммарный объём импортов 1024 МБ
Таймаут SQL 60 с
Строк результата 10 000
Объём результата 20 МБ
Параллельных SQL 5
Реплик истории чата в контексте 4
База знаний: формат
8 типов записей: metric, business_term, business_rule, restriction, relationship, synonym, column, dataset. Статусы: draft, active, archived. Экспорт/импорт — YAML или JSON, schema_version: 1:

```yaml
schema_version: 1
entries:
  - kind: metric
    key: avg_check
    title: Средний чек
    status: active
    data:
      description: Средняя сумма заказа
      formula: AVG(sales.orders.amount)
      unit: руб.
```

Ссылки между записями — "metric:avg_check" в поле refs/target; при импорте проверяется ссылочная целостность, при ошибках импорт отклоняется целиком. Изменение схемы источника помечает связанные записи «требует проверки».

Экспорт результатов
.sql (фактически выполненный SQL + комментарий с источником, временем, моделью), .csv (UTF-8 BOM, «;»), .xlsx, .html (таблица + график).

Резервное копирование и восстановление

```bash
scripts/backup.sh                                  # backups/appdb_*.dump + pbi_data_*.tar.gz + env_*.backup
scripts/restore.sh backups/appdb_<stamp>.dump backups/pbi_data_<stamp>.tar.gz
```

Бэкап включает: БД приложения (пользователи, настройки, БЗ, чаты, метаданные), volume pbi_data (Parquet-файлы импортов, отчёты об ошибках), .env. Частоту запуска задаёт заказчик (cron/планировщик). restore.sh откатывает состояние к бэкапу — данные, созданные после, пропадут. После удаления чатов данные удаляются из БД, из старых бэкапов — по ротации.

Обновление

```bash
scripts/backup.sh
git pull
docker compose up -d --build      # миграции Alembic применяются автоматически при старте backend
curl -s http://localhost:8090/api/health
```

Удаление

```bash
docker compose down               # контейнеры и сеть; данные в volumes сохраняются
docker compose down -v            # ВНИМАНИЕ: удаляет volumes appdb_data и pbi_data
```

Офлайн-поставка (без доступа к PyPI)

```bash
scripts/build_wheels.sh           # wheels под linux x86_64 / cp312 в backend/wheels
```

В backend/Dockerfile замените
RUN pip install --no-cache-dir -r requirements.txt
на
COPY wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt
Базовые образы переносятся через docker save postgres:16-alpine python:3.12-slim node:20-alpine nginx:1.27-alpine -o base-images.tar → docker load -i base-images.tar.

Query Accuracy

```bash
python3 acceptance/run_qa.py --base http://localhost:8090 --email admin@company.ru --password '<пароль>'
```

Скрипт задаёт 14 вопросов, сравнивает результат с эталонными запросами (acceptance/qa_cases.json) и пишет отчёт acceptance/qa_report.md (точность, среднее и максимальное Time to Answer).

Известные ограничения MVP
Импорт: только CSV/XLSX; объединение с PostgreSQL и между наборами в одном запросе не поддерживается.
Экспорт PDF не реализован (есть HTML).
Зависимости метрик по тексту formula не отслеживаются — при изменении схемы помечаются только явные привязки (column, relationship, refs/target).
Точность зависит от локальной модели; на 7B-модели один вопрос занимает ~20–30 с, целевой ориентир ~2 мин выдерживается.
Аутентификация — локальные пользователи (без SSO/LDAP); восстановление пароля — администратором.
Мобильная верстка не оптимизирована (требование ТЗ — desktop).
Следующие шаги
Расширить тестовый набор Query Accuracy до 40–60 вопросов на пилотной базе и зафиксировать baseline.
Автопометка метрик по зависимостям из formula/sql.
Экспорт PDF и «поделиться» результатом.
Ротация истории чатов по настраиваемому сроку хранения.
Роутер моделей (несколько LLM-endpoint с выбором по задаче).
PBI_EOF
wc -l README.md
grep -n "^## " README.md

Ожидается ~200 строк и 11 заголовков `##` (`Состав репозитория`, `Требования`, `Быстрый старт`, …, `Следующие шаги`).

**Фактический замер** (демо-стенд, `qwen2.5-coder:7b` через Ollama, 14 кейсов, `acceptance/qa_report.md`): Query Accuracy **92.9%**, Time to Answer среднее 27.4 с, максимум 43.4 с. Результат зависит от модели и прогона: один прогон — ориентир, не гарантия.
