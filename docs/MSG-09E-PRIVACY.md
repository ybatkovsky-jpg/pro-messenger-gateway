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
