# План разработки

MSG-01: bootstrap, CI, smoke test.
MSG-02: PostgreSQL, tenant isolation, transactional outbox, idempotency.
MSG-03: Telegram Bot API, webhook secret, inbound/outbound, attachments. User must initiate bot chat. MTProto feasibility separately.
MSG-04: Bitrix24 OAuth installation, token refresh, custom Open Lines connector, bidirectional delivery and CRM binding. Verify actual API permissions on test portal.
MSG-05: Russian admin UI, roles and audit.
MSG-06: MAX official bot API; first-contact feasibility separately.
MSG-07: WhatsApp official Cloud API, consent, template costs; unofficial clients excluded from production baseline.
MSG-08: AI draft and approval, opt-out, human handoff.
MSG-09: security, retries, load and recovery tests.
MSG-10: isolated pilot, owner approval before production.

Acceptance: duplicate events do not duplicate messages; cross-tenant access denied; no secrets or client data in logs/Git; outbound retries bounded; delivery state distinguishes accepted from delivered. No production deployment without approval.

## Измеримые критерии приёмки

### MSG-01
- Чистый checkout, Python 3.12: установка requirements-dev.txt и pytest exit 0, минимум один тест.
- GET /health возвращает HTTP 200 и точный JSON {"status":"ok"}.
- CI push и PR на актуальном HEAD завершены success; это только smoke, не проверка БД или безопасности.
- .env, сессии и реальные секреты отсутствуют в tracked files; .gitignore проверен.
- PR в main открыт, review до merge; production не изменён.

### MSG-02
- Migration runner применяет 001 на чистой PostgreSQL, повторный запуск не меняет схему; ошибка откатывает транзакцию. Проверка на реальной PostgreSQL в CI.
- Runtime role не владелец таблиц, без BYPASSRLS; RLS на всех tenant-scoped таблицах, отсутствие tenant context запрещает доступ.
- Два тестовых tenant: SELECT/INSERT/UPDATE/DELETE чужих строк запрещены или не затрагивают строки; composite FK отвергает чужие связи. Проверить runtime role, не superuser.
- Два параллельных inbound события с одинаковым ключом создают ровно одну запись; outbound message и outbox атомарны, injected failure оставляет ноль частичных записей.
- Проверить worker lease, bounded retries и uncertain state без слепого повторения; credentials encrypted, audit без секретов, consent и CRM mapping.
- Все unit и real-PG integration tests проходят на точном HEAD; список пропусков и CI evidence зафиксированы. До выполнения всех критериев WIP, merge/deploy запрещены без review.
