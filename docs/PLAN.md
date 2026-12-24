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
