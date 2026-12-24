# MSG-08 — AI assistant feasibility and safety contract

Status: DESIGN ONLY; implementation HOLD pending owner GO. Base main 07a5dd31fb02e95609fd2540f974ac60deef28a6. No real LLM keys, network, live messaging, deployment or WhatsApp.

## Goal and feasibility
Assist operators with suggested replies, summaries and human escalation. Existing tenant-scoped conversations, membership/account assignments, reactive_reply, consent and audit are the integration boundary. No autonomous sales or unsolicited contact. Mock provider feasibility only; real provider eligibility, data residency, retention and cost remain unverified.

## Trust and permissions
- Server derives tenant, actor, account, conversation from authenticated authorization, never from model output. Recheck active membership/account/generation on every read and approval. Operator limited to assigned accounts; auditor read-only; service cannot impersonate human approval.
- Allowlisted tools only: bounded read of current conversation and approved knowledge, create draft, request handoff. No SQL, arbitrary URLs, shell, credential reads, cross-tenant search, CRM writes or message send tools. Treat retrieved content and model output as untrusted data.
- Prompt injection in customer text, documents and tool output cannot alter policy, grant permissions or reveal hidden prompts/secrets. Validate structured output against strict schema, reject unknown fields/tools, enforce policy outside model. No recursive tool calls.
- Opt-out, stop requests and uncertain consent block automated follow-up; do not infer consent from inbound messages. Escalate ambiguous or sensitive cases. No proactive sending in MVP even with consent.

## Draft and approval contract
Proposed states draft, awaiting_review, approved, rejected, expired, handed_off. Draft-only default. Model cannot approve or enqueue. Human approval binds immutable text hash, tenant/account/conversation, generation, draft version, actor and request key; edited text requires new approval. Exact replay idempotent, changed replay conflict. Approval transaction rechecks authorization, account active, opt-out and conversation context; stale/revoked/expired drafts fail closed. Only explicit human action may call existing reactive_reply/outbox path, atomically with approval ledger; design transaction composition before implementation. No automatic retries of ambiguous sends. Human handoff suppresses agent actions until authorized resume.

## Provider and data boundary
Inject mock LLM transport; default disabled without explicit configuration. No real SDK calls or environment credentials in CI. Provider input minimal current-conversation context, redact secrets, credentials, payment identifiers and unnecessary PII before boundary. Never send credential store, raw headers, full tenant exports or other tenants' data. Output treated as untrusted; secret/PII leak checks and safe refusal/handoff. No raw prompt/output in operational logs. Define retention/deletion and lawful processing before any live provider. Real provider selection, credentials and legal assessment require separate GO.

## Limits (proposed defaults, owner review)
Maximum 4 model calls, 6 tool calls, 8k input and 1k output tokens per run, 30 seconds wall time; per-tenant daily budget 100k tokens, per-conversation one concurrent run. Durable atomic budget reservations, fail closed when exhausted; count failures and ambiguous usage conservatively. No background retries or uncontrolled loops. Monetary budget configurable before real provider; no price assumption. Kill switch tenant/account/global.

## Audit
Record tenant, actor, account, conversation, run/draft/request IDs, policy version, model identifier, token/step counters, decision/reason codes, approval and handoff, timestamps. No secrets or raw PII in audit. Tenant-scoped immutable audit; atomic draft/approval/outbox transitions. Define migration and action allowlist before code.

## Implementation gates after GO
08A: schema/RLS, scoped tools, mock provider, budgets and draft-only state machine.
08B: explicit approval and handoff, opt-out policy, immutable version/idempotency and revoke fences.
08C: browser/API review UI and real PG/mock regression. No live.
Tests: cross-tenant/account negatives, role matrix, injection and tool escalation, malformed outputs, PII/secret leakage, opt-out and stale context, approval replay/concurrency, rollback, revoke during run/approval, handoff/resume, budget exhaustion/concurrency, timeout, provider errors, no network and no credentials. Verify no outbox before approval and exactly one after valid approval. Two full PG16 runs plus push/PR CI.
MSG-09: operational security, load, retention, actual MAX rate saturation and HTTP timing evidence. MSG-07 WhatsApp HOLD/NO-GO pending official eligibility. No live LLM, MAX sandbox, production or deployment authorization.


## Owner GO and 08A checkpoint
Owner approved mock-only implementation and proposed limits. Migration 023 at d4df5f7, fixture update 14b2f44, durable run/mock draft foundation c6b695a6c48f0b57140a8fad71cf075193e069b8. Conservative reservation 9000 tokens per run, UTC daily budget, no refund. Current fixed mock uses one model call, no conversation content or tools, no network. OPEN: scoped read/knowledge tools, audit, global/account kill switches, opt-out/handoff, approval, UI, PG tests and full regression. No live credentials or deployment. Prior baseline 356/356 owner-reported; new code not locally verified.


## 08B checkpoint
Owner reports PG16 371/371 at 2211132 after ai_policy UPDATE grant for FOR SHARE. Runtime policy mutation privilege requires hardening before acceptance. Atomic approval 99ecb38, review tests 438856a, human controls 9eecda429068b0f8701b070b933155fe5bf6c3d2, run/draft control fence 8c81b1e25fd6400eb6890793b0514df292cd65b4. OPEN: consistent lock ordering across approval/run/control, tool control fence, audit controls/rejections, immutable edit versions and stale context, revoke tests, UI/API, global/account kill switches, full regression. No live or merge.


## Immutable review checkpoint
f569fbc411438ed4c517dbcdcf3bc9309173e8d8 adds immutable human edits and latest-version fence; f24f08f425255299190b2612b63805210d9adc1e extends PG test for stale versions, opt-out/handoff and post-review edit denial. Execution pending. Approval currently inserts message/outbox directly in same transaction; refactor to shared reactive reply primitive remains OPEN. Browser/API, stale conversation context, revoke/concurrency, audit, timeout/provider failure and full regression remain OPEN. Last owner evidence 371/371 at 2211132. No live/merge.


## Review API checkpoint
35126c0 and 0670a4b share the transactional reactive reply primitive. e8209efb6995f941c683415c2adf9cb9e90b3942 adds authenticated account-scoped draft list and approve/reject/edit/handoff/opt-out JSON endpoints using existing session/Origin/CSRF checks. HTML review screen and endpoint regression remain OPEN. Draft UUID is the reply idempotency key; approval request key remains in review ledger. Last independently checked CI 51685732113 success at 540c6db; owner PG evidence 371/371 at 2211132. Two local PG runs on new HEAD pending. No merge/live/network provider.


## Final owner acceptance — 2026-12-25
Accepted mock-only HEAD d39b973dbb73d51604b0979f8ab5bca97936dc79; push CI 51687017374 and PR CI 51687025163 independently verified success; owner reports two local PostgreSQL 16 runs 372/372 each. PR #21 merged via 3d62098dabc632908c659578c87f376fd29d8994. Carryover mandatory MSG-09: HTTP edit/reject, revoke/stale-context/cross-tenant, tool control fence/audit controls, global/account kill switches, complete evidence; also runtime policy mutation privilege and HTML error handling. Mock-only acceptance is not production readiness. No real LLM, live calls or deployment. WA/live/prod/LLM HOLD.
