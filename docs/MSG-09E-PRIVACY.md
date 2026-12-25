# MSG-09E — OPEN
## Inventory
- Credential encryption: GATEWAY_CREDENTIAL_KEYS, GATEWAY_CREDENTIAL_CURRENT; AES-GCM versioned keys, encrypted_credential and bitrix_installation envelopes. Keys separate from DB backups; restrict secret-store access.
- Telegram/MAX bot tokens and webhook secrets: encrypted tokens, hashed webhook secrets; rotate provider token and webhook secret separately, verify revocation of old token before resuming.
- Bitrix OAuth/access/refresh/application tokens: encrypted envelope; no raw request logging; revoke at provider and tombstone installation.
- Browser password hashes, session/CSRF hashes, throttle pepper; rotate pepper with session invalidation plan, never log cookies.
- PostgreSQL DSNs, backup encryption keys, CI credentials: separate roles, least privilege, no shell tracing or committed .env.
- Personal data: inbox raw payload, message body and sender/chat identifiers, CRM bindings, AI drafts, audit actor/target identifiers. Encryption of credentials is not encryption of all PII.
## Proposed retention (owner/legal approval required)
Raw inbox 30 days after terminal materialization; message/draft 180 days; audit 365 days; backup 30 days. No automatic deletion enabled. Legal hold, contractual obligations and applicable data residency rules override proposed periods.
## Deletion procedure
Authenticate request and scope tenant/subject; identify all dependent records and provider copies; freeze relevant processing; dry-run counts and FK dependency graph; obtain owner/legal approval; execute privileged tenant-scoped transaction, preserve required financial/audit records with minimized identifiers where lawful; verify no orphan rows or cross-tenant changes. Backups expire on schedule; restored backups must reapply deletion ledger before access. Existing runtime DELETE restrictions must not be bypassed by ordinary API. Implement and test dedicated maintenance tooling before pilot. No deletion performed.
## Canary acceptance
Use synthetic unique secret and PII markers; exercise credential failures, webhook errors, mock HTTP, AI tools, browser errors; capture application logs, access logs, audit, response bodies and CI artifacts. Assert absence of markers except explicitly authorized data responses/storage. Test malformed tokens and exceptions. Never use real secrets. Current evidence incomplete.

## Implementation and measured evidence — 2026-12-25 (mock-only)
Status: tenant-erasure tooling implemented and locally evidenced; retention is policy + dry-run only; no production erasure and no automatic deletion.

### Implemented (adb6fa0, migration 029)
- `backend/privacy.py`: privileged-only tenant erasure. Discovers every `public` table with `tenant_id` plus `tenant` itself, computes FK child→parent order (cycle fails closed), deletes in one transaction and writes one `privacy_deletion_ledger` row. `tenant_table_counts` is a read-only dry-run. `retention_preview` only counts candidates.
- `scripts/privacy_delete.py`: CLI `preview`, `delete --confirm DELETE`, `export`, `reapply`, `retention-preview`. Requires `PRIVACY_ADMIN_DSN` (migration/admin connection); never imported by the runtime request path.
- `migrations/029_privacy_deletion_ledger.sql`: append-only ledger (`request_key` unique, reason, counts jsonb, total_rows, executed_at/by); FORCE RLS, runtime has no table privilege; trigger rejects UPDATE/DELETE/TRUNCATE.
- Preserved by design across erasure (identity/boolean metadata only): `ai_control_audit`, `ai_control_cancellation`, `privacy_deletion_ledger`. All other tenant-owned rows are deleted, including conversation, message, inbox_event, outbox, credentials, consent, membership, browser sessions and tenant-scoped `audit_event`. Global tables (`app_user`, `login_credential`, `ai_global_control`, `schema_history`) are not tenant-scoped and are not touched; orphan users remain.

### Evidence
- PG16 tests in `tests/test_postgres.py`:
  - `test_privacy_tenant_deletion_ledger_and_isolation`: preview read-only; deletion removes every tenant-owned row for a delivery_case tenant (≥9 tables), survivor tenant unchanged, ledger counts match, replay idempotent, request_key conflict rejected, append-only trigger and runtime denial, JSON export.
  - `test_privacy_reapply_ledger_after_simulated_restore`: fresh migrated DB with restored rows; reapply removes them, records original ledger id, second replay `already_recorded=true`.
  - `test_privacy_canary_end_to_end_redaction`: synthetic PII/secret markers absent from webhook 403/200 responses, AI tools (metadata only), credential wrong-key error and ciphertext, Telegram mock 500 / MAX mock 401 echo bodies, browser login error pages, audit_event/ai_control_audit rows, caplog and response bodies.
- Full local PG16 at adb6fa0: 400 passed, 1 warning, 178.12s.
- Real disposable drill at adb6fa0 (fresh source+target PG16, 29 migrations): `retention-preview` eligible {inbox_event 1, message 1, ai_draft 0, audit_event 1}; preview 7 rows; `pg_dump -Fc`; CLI delete 7 rows with ledger id; export JSON; `pg_restore` restored 7 rows; CLI `reapply` removed them (`already_recorded=false`, same ledger id); second reapply `already_recorded=true`; ledger one row; both DBs dropped. Result `PRIVACY_DELETE_RESTORE_REAPPLY_PASS`. Log local `.supervisor/privacy-drill-adb6fa0.log`.
- Retention policy values and `auto_delete=false` are reported by `retention-preview`; no row is changed by that command.

### Not covered / remains
Retention enforcement and automated purge, legal-hold workflow, data-subject (rather than whole-tenant) erasure, provider-side copies (no live), backup expiry automation, independent key escrow. Legal/owner approval is still required before any real erasure. No production run.
