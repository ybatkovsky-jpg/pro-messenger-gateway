# MSG-10 — planning only, HOLD
No pilot or provider traffic until MSG-09 critical/high closure, explicit owner GO and isolated environment approval.

## Entry gates
- Exact accepted SHA, two fresh PG16 runs, push/PR CI success, security evidence and owner sign-off.
- Verified pinned container digest/build, dependency lock, private DB, HTTPS perimeter, browser accessibility/session checks, backup/key recovery and tested rollback.
- Dedicated synthetic tenant, test Telegram bot and test Bitrix portal/Open Line; no customer contacts, production tokens or CRM records. MAX separately gated; WhatsApp and real LLM excluded.
- Owner provisions scoped test credentials via protected environment/secret store, not chat, repository or logs; dedicated service identity, owner/admin/operator/auditor test accounts, assigned and unassigned operator, foreign tenant negative account.
- Owner supplies isolated HTTPS domain, TLS, test portal identity, allowed test recipients, maintenance contact and explicit start/stop approval.

## Seven-day target (proposed, starts after GO)
Day 1: baseline health, restore, roles and test webhook registration. Day 2: inbound dedup and drain. Day 3: Bitrix routing/reply/receipt. Day 4: consent/revoke and fault injection. Day 5: mock AI review and privacy negatives. Day 6: sustained synthetic load, queue recovery and rollback rehearsal. Day 7: reconcile evidence and owner decision. No automatic promotion.

## Metrics
Daily: accepted vs durable unique inbox and inbound messages; zero lost acknowledgments and duplicate materialization; p95 ingress <500ms at agreed load; queue depth/oldest age/drain; unexpected 5xx, retries/uncertain deliveries, tenant isolation violations, credential/log canaries; RPO <=24h and RTO <=4h measured on isolated restore. Proposed stop criteria: any cross-tenant exposure, secret leak, unauthorized send, lost ack, duplicate send, critical/high security issue, or failed rollback. Availability and queue age targets require owner agreement before start.

## Stop and rollback
Stop ingress at isolated proxy, disable AI and workers, revoke test webhook/provider credentials where appropriate, preserve sanitized evidence and uncertain delivery ledger, never blindly replay. Restore last verified backup to separate DB with matching keyring; validate integrity, RLS, roles and reconciliation before switching isolated traffic. No destructive downgrade or production changes. Owner authorizes restart only after root cause, regression and evidence.

## Owner readiness checklist — 2026-12-25
All items pending until verified; planning only. Owner: isolated host with working Docker daemon, DNS/TLS and private PG16; dedicated Telegram test bot token and webhook secret; test Bitrix portal, OAuth client ID/secret, installation/application token and Open Line permissions; separate backup encryption key and credential keyring with recovery copy. Supply secrets only through protected deployment secret store. Test identities: owner, admin, assigned operator, unassigned operator, auditor, service and foreign tenant; synthetic recipients allowlist. Engineering: close all critical/high and carryover gates in MSG-09I, verify exact SHA and rollback, record baseline and agree availability/queue age targets. Owner approves seven-day window, responsible contact, daily evidence review and stop/restart authority. No production data, real LLM, WA or MAX live unless separately authorized. Day 7 is decision point, not automatic promotion.
