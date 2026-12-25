# MSG-09A initial threat model
Baseline 16969c6; owner GO. OPEN, not a completed security audit.

## Assets and boundaries
| Boundary | Assets | Required controls |
|---|---|---|
| Internet to FastAPI webhook | provider identity, customer payload | authenticated installation resolution, bounded body, replay/conflict handling |
| Browser to API | session, CSRF, tenant selector | exact Origin, secure cookies, role/account scope, proxy isolation |
| Runtime to PostgreSQL | tenant data, membership, queues | forced RLS, composite FKs, least privilege, trusted GUC boundary |
| Worker to provider | encrypted credentials, delivery identity | pinned endpoint, TLS, lease fencing, uncertain outcomes |
| Human to AI review | draft, consent, approval identity | immutable versions, current context, explicit approval, atomic outbox |
| Model to tools | untrusted output and context | strict allowlist, no network, budgets, control fences |
| Operator to backup/host | keys, DB snapshots, service config | isolated access, encryption, recovery evidence |

## Verified findings
Reviewed backend/main.py, ai_agent.py, ai_boundary.py, ai_review.py on baseline.
| ID | Provisional severity | Finding | Closure evidence | Status |
|---|---|---|---|---|
| SEC-09-01 | High | read_tool lacks conversation control check | PG opt-out/handoff denial and unchanged tool count | OPEN |
| SEC-09-02 | High | model handoff only changes run status | durable control and subsequent run denial | OPEN |
| SEC-09-03 | High | approval lacks conversation freshness check | stale inbound/context negative, concurrent serialization | OPEN |
| SEC-09-04 | High | runtime UPDATE privilege on ai_policy | least privilege migration and direct SQL negative | OPEN |
| SEC-09-05 | Medium | edit_draft checks literal backslash-x00 rather than NUL | validation negative | OPEN |

## Unverified threat hypotheses
Critical candidates: cross-tenant access, credential disclosure, unauthorized send. High candidates: forged webhook, session takeover, stale membership, duplicate delivery, proxy bypass, queue starvation, backup/key loss. Inspect migrations, connector code, auth/session and tests before assigning final severity. No closure inferred from previous green CI. Carryover 09B–09I remains mandatory. No live/prod/LLM/WA or merge.

## Evidence checkpoint
HEAD 10d9e04c986da1d260de44873262d904ccbc239c: owner local full PG16 372/372; independently verified push CI 51688762955 success. Draft PR #22. SEC-09-01 e84f3b4, SEC-09-02 588432e, SEC-09-05 eb78909, SEC-09-04 migration025 fb40eaa and call-site updates implemented, targeted negatives pending. SEC-09-03 implementation pending. No finding CLOSED solely from full regression. Merge HOLD.

## Finding disposition — 2026-12-25
Tested SHA aa6468ceba9a813c5f961a650ef1020b39f8f29a, owner PG16 385/385, push CI 51699552006 and PR CI 51699560068 success.
| Finding | Code evidence | Test evidence | Disposition |
|---|---|---|---|
| SEC-09-01 | e84f3b4 require_control before tool counter | ed2aede test_ai_context_and_control_fences | targeted defect fixed; broader concurrency open |
| SEC-09-02 | 588432e durable handoff control | ed2aede handoff regression | targeted defect fixed; broader concurrency open |
| SEC-09-03 | b082320 / bfc262d / 9aeee73 inbound revision and approval fence | ed2aede stale inbound; 17c77e2 concurrent review | OPEN High: concurrent ingress/revoke/policy not established |
| SEC-09-04 | fb40eaa migration025 and lock_ai_policy | ed2aede runtime UPDATE denial | targeted privilege defect fixed; privileged policy concurrency open |
| SEC-09-05 | eb78909 NUL validation | ed2aede NUL negative | targeted defect fixed |
No overall security closure. Administrative audit, queued send cancellation and all environmental carryover remain mandatory. No GO.

## Follow-up disposition — 234c554 (supervisor-reported evidence)
SEC-09-03: targeted freshness and serialization defect fixed in tested scope, not unrestricted concurrency closure. At 23afbec four PG16 tests passed: concurrent ingress blocks stale approval; approve versus revoke (six iterations); in-flight approval followed by revoke cancels pending; approve versus opt-out. Revoke per-message failed audit added at a1bc6c2 and asserted at c8d6989. At 234c554 six approve-versus-policy-disable iterations succeeded then cancelled pending, with cancellation ledger and no pending residue. Disable-first denial is covered separately, not demonstrated as a winning concurrent schedule in that run.
09D: 022e024 verifies admin audit, account/global scope, pending cancellation, processing untouched, no resurrection and append-only permissions. c2079ca verifies durable authorized AgentDenied audit after rollback and original error preservation when audit fails. e0c3b31 verifies HTTP stale context 409 and revoked account 403/409, no review/outbox, denied audit count >=2. 448363a adjusts two legacy audit count assertions; targeted rerun passed. Worker claim versus administrative disable and deadlock freedom remain OPEN; no universal concurrency guarantee. Exact HTTP audit request correlation remains unverified. Full final regression and exact CI pending. Environmental proxy/browser/live deferred-OPEN under owner mock-only scope. No merge or live authorization.

## Worker-vs-disable race result — 87062bf, 2026-12-25
`test_ai_worker_claim_vs_admin_policy_disable` PASSED 8.64s (rerun 12.31s): disable-first cancels the pending reply to failed and the worker makes 0 HTTP calls; in 6 barrier races the worker claimed first and its delayed (0.12s) mock HTTP send finished accepted with 0 `ai_control_cancellation` rows for those replies; no thread error/deadlock; policy re-enabled in finally. The worker claim/processing vs administrative disable residual above is closed for these tested schedules; no universal concurrency/deadlock-freedom claim. HTTP denied-audit exact request_id correlation is not separately asserted (rows counted by action/result/target). The three legacy audit assertions updated in 448363a pass; full PG16 at 234c554 = 411 passed, 1 warning, 229.17s.
