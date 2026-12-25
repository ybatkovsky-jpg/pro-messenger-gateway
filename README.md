# PRO Messenger Gateway

Независимый шлюз мессенджеров для Битрикс24 и других CRM: адаптеры входящих/исходящих сообщений, надёжная очередь (transactional inbox/outbox), аудит, согласия, роли и RLS, русскоязычный веб-интерфейс и AI-черновики с обязательным ручным подтверждением.

> **Статус: MSG-09 — mock-only RC. Технически принят (GO) и влит в `main`.**
> Это не production-ready: реальные интеграции, Docker-сборка/развёртывание, реальный браузер и внешний периметр не проверялись и остаются deferred-OPEN для MSG-10.

## Текущее состояние

- Слияние PR #22 в `main`: merge-коммит `1a024dd69f4de5ba8fd9833b0b5aeec0023a7496`; принятый кандидат `a49f8f7182bed837b602280978e8bbf2c977b7d7` (дерево совпадает).
- Этапы **MSG-01…MSG-09** приняты и влиты (mock-only, синтетические данные, без live-вызовов провайдеров). PR #22 — `MERGED`.
- Финальная верификация на PostgreSQL 16.4: два независимых полных прогона — **412 passed, 1 warning, 0 failed** (269.36s и 197.07s). Предупреждение: `StarletteDeprecationWarning` про `httpx`/`starlette.testclient`.
- CI на точном SHA кандидата: push `51725925743` — success, pull_request `51725932051` — success. Post-merge CI на merge-коммите `1a024dd`: push `51771678635` — success.
- Техническая приёмка: **GO для mock-only RC**. Открытых Critical/High в согласованном объёме нет.
- Следующий этап — **MSG-10**: Docker/тестовый стенд, браузерная проверка, внешний HTTPS-периметр, подключение реальных мессенджеров, пилот.

## Что реализовано

- **PostgreSQL 16**: 29 миграций, FORCE RLS и composite FK, роли приложения (`gateway_runtime`, `gateway_browser_auth`), миграционный раннер с защитой от параллельного применения и проверкой контрольных сумм.
- **Очередь**: transactional inbox/outbox, `SELECT … FOR UPDATE SKIP LOCKED`, lease/fencing, ограниченные retry, `uncertain` при неоднозначной отправке, идемпотентность и дедупликация.
- **Telegram**: исходящая отправка и webhook-ingress с проверкой секрета, дедупликацией и материализацией сообщений (mock transport).
- **Bitrix24**: OAuth-установка/обновление/переустановка, Open Lines connector, привязка линий, доставка входящих в Bitrix, ответы менеджеров, lifecycle/uninstall, receipts, CRM REST 3.0 привязка и идемпотентная синхронизация (mock HTTP).
- **MAX**: mock-only адаптер, входящие/исходящие, консервативное ограничение частоты через PostgreSQL advisory lock и cooldown (~1.96/с на аккаунт; не полная ёмкость 30/с).
- **Веб-интерфейс и доступ**: локальный вход, сессии, CSRF/Origin, роли owner/admin/operator/auditor/service, настройка и отзыв аккаунтов, ответы операторов, аудит, fail-closed replay.
- **AI (mock-only)**: черновики без внешней LLM, ручное одобрение/отклонение/редактирование, scoped tools, бюджеты, durable `denied`-аудит, глобальные/аккаунтные/тенантные kill switches с отменой pending-ответов.
- **Секреты и приватность**: AES-GCM шифрование credential-конвертов с версиями ключей, редактирование логов, consent, canary-тесты, tooling удаления тенанта с append-only ledger, dry-run preview политики хранения.
- **Восстановление**: encrypted backup drill, реальный `pg_restore` failure probe, проверка RLS после restore, восстановление синтетического credential по внешнему ключу.

## Границы и deferred-OPEN (для MSG-10)

- 09B — реальный браузер (клавиатура, 200% zoom, контраст, reduced motion) и развёрнутый trusted proxy/периметр.
- 09F — изолированный HTTPS-периметр и измерение нагрузки через него.
- 09H — Docker image/digest/build/health smoke, полная фиксация зависимостей.
- Live-интеграции: реальные токены Telegram/MAX/Bitrix24/CRM и реальный LLM. WhatsApp (MSG-07) остаётся HOLD/NO-GO до официального подтверждения условий.
- Retention — только политика и dry-run preview: автоматическое удаление, legal hold и subject-level erasure не реализованы (нужно одобрение владельца/юридически).
- Независимый key escrow не подтверждён; MAX pacing не гарантирует полную ёмкость; универсальная deadlock-freedom не доказана.
- Production не обновлялся и не разрешён; автоматический деплой запрещён.

## Проверка

Требования: Python 3.12, PostgreSQL 16, зависимости из `requirements-dev.txt`.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# PostgreSQL 16 должен быть доступен; тесты создают свежую БД на каждый модуль
$env:TEST_DATABASE_URL='postgresql://postgres@127.0.0.1:55433/gateway_test'
.venv\Scripts\python.exe -m pytest -q
```

Ожидаемо на принятом кандидате: **412 passed, 1 warning** (~3–4.5 мин; warning — `StarletteDeprecationWarning` про httpx/TestClient). Тесты требуют реальный PostgreSQL 16, HTTP-провайдеры замоканы; live-сеть не используется.

Полезные команды:

```powershell
# миграции на отдельную БД (привилегированное подключение)
$env:MIGRATION_DATABASE_URL='postgresql://postgres@127.0.0.1:55433/gateway_dev'
.venv\Scripts\python.exe -m backend.migrate

# локальная нагрузка и restore drill — только disposable PG16; нужные env-переменные см. в docs/MSG-09F-LOAD.md, docs/MSG-09G-RESTORE.md
.venv\Scripts\python.exe -m scripts.load_ingress --count 30 --interval 0.1
.venv\Scripts\python.exe -m scripts.restore_drill
```

## Структура

- `backend/` — FastAPI-приложение и сервисы: auth, audit, consent, queue, credentials, browser UI, AI, privacy, connectors.
- `migrations/` — SQL-миграции 001–029.
- `tests/` — интеграционные тесты (PostgreSQL 16) и unit-тесты c mock HTTP.
- `scripts/` — `load_ingress`, `restore_drill`, `restore_archive_failure_probe`, `restore_rollback_probe`, `privacy_delete`, `package_smoke`.
- `docs/` — планы, threat model, evidence и runbooks этапов.

## Документация

- [MSG-09I-EVIDENCE.md](docs/MSG-09I-EVIDENCE.md) — индекс evidence, статусы гейтов и ограничения
- [MSG-09A-THREAT-MODEL.md](docs/MSG-09A-THREAT-MODEL.md) — threat model и dispositions findings
- [MSG-09C-RATE-EVIDENCE.md](docs/MSG-09C-RATE-EVIDENCE.md), [MSG-09E-PRIVACY.md](docs/MSG-09E-PRIVACY.md), [MSG-09G-RESTORE.md](docs/MSG-09G-RESTORE.md), [MSG-09F-LOAD.md](docs/MSG-09F-LOAD.md), [MSG-09H-09I-RELEASE.md](docs/MSG-09H-09I-RELEASE.md)
- [MSG-10-PILOT-PREREQUISITES.md](docs/MSG-10-PILOT-PREREQUISITES.md) — предпосылки следующего этапа (план, не разрешение на live)
- [ROADMAP.md](docs/ROADMAP.md), [PLAN.md](docs/PLAN.md) — планирование и критерии приёмки (исторические материалы)

## Правила работы

- Запрещено хранить секреты, сессии и реальные данные клиентов в Git.
- Изменения — через отдельные ветки и PR; автоматический production-деплой запрещён.
- Merge и deployment — только по отдельному разрешению владельца.
- Live-провайдеры, реальные ключи и production-данные в тестах не используются.
