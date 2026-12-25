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
