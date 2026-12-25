# MSG-09 — Hardening and evidence

Status: PLAN / OPEN. Baseline main 3d62098dabc632908c659578c87f376fd29d8994.
MSG-08 accepted mock-only at d39b973; owner PG16 372/372 twice; push 51687017374 and PR 51687025163 success.
No production, live provider, WhatsApp or real LLM calls. Isolated synthetic data only. No deployment or merge without separate owner GO.

Mock-only RC update 2026-12-25: engineering evidence for 09A/09C/09D/09E/09G is recorded in `docs/MSG-09I-EVIDENCE.md`. 09B real browser/proxy, 09F isolated HTTPS perimeter, 09H Docker digest/build remain deferred-OPEN for live per owner decision. No merge; owner GO pending.

## Execution order and acceptance matrix

| Gate | Scope | Required evidence | Status |
|---|---|---|---|
| 09A | Inventory, threat model, critical/high remediation | Assets/trust boundaries, attack paths, severity, owner, mitigation and negative test; zero unresolved critical/high | OPEN |
| 09B | MSG-05A/B browser/session/proxy carryover | Session concurrency, tenant switch/logout, role/account matrix, CSRF/Origin, trusted host, forwarded-header stripping, direct-port isolation; replay fail closed; real browser keyboard, 200% zoom, contrast, reduced motion | OPEN |
| 09C | MSG-06 MAX rate and queue hardening | Actual HTTP-start timestamps with mock transport; 30/s per bot and 2/s per dialog under saturation and concurrent workers; expiry/retry/revoke fences; no provider network | OPEN |
| 09D | MSG-08 AI carryover | HTTP edit/reject, stale context, revoke, cross-tenant/account, tool control fences, audit controls, global/account kill switches default deny, immutable approval, no preapproval outbox, exactly one after, budget/concurrency/timeout, injection/PII; policy UPDATE privilege hardening and RU HTML errors | OPEN |
| 09E | Secrets and privacy | Secret inventory, rotation, least privilege, encrypted storage, redacted logs/errors/metrics/traces, synthetic canary tests; no raw payload or token in evidence; retention policy and deletion procedure | OPEN |
| 09F | Performance and abuse controls | 10 valid messages/s for 900s (9000 messages), ingress p95 <500ms measured end-to-end to durable commit; queue drain, error rate, duplicates, loss, resource utilization; rate-limit negatives and tenant fairness | OPEN |
| 09G | Backup/restore | Encrypted isolated backup, restore to fresh PG16, migration/checksum and integrity checks, synthetic message reconciliation, measured RPO <=24h and RTO <=4h; key recovery and access control | OPEN |
| 09H | Packaging and operations | Decide Docker/compose based on reproducibility; pinned images/deps, nonroot, private DB, health/readiness, least privilege, secret injection, resource limits; runbooks for install/rollback/incident/recovery/rotation/queue | OPEN |
| 09I | Final regression and acceptance | Two full fresh PG16 runs, mock HTTP, browser evidence, dependency/image scans, exact SHA push/PR CI success, evidence index, explicit owner GO | OPEN |

## Threat model initial register
Provisional severity, verify in 09A. Critical: tenant escape, credential exposure, unauthorized external send. High: forged webhooks, session takeover/CSRF, stale authorization, duplicate delivery, replay, provider timeout ambiguity, queue starvation, AI prompt/tool escalation, backup/key loss, direct-port/proxy bypass. Map each to code, test, evidence and residual risk. No claim of closed findings before tests.

## Measurement protocol
Record exact SHA, hardware, OS, PG version, configuration, workload distribution and mock transport. Use monotonic timing for latency and HTTP starts, report p50/p95/p99, throughput, status counts, DB durable event counts and drain duration. Separate normal load from duplicate/invalid/overload tests. Proposed additional targets: zero lost acknowledged events, zero duplicate materializations, zero unexpected 5xx at nominal load. No fabricated provider acceptance. MAX rate windows must be measured at actual mock HTTP invocation, not claim reservation alone.
Backup: timestamp last recoverable committed marker and incident reference; RPO difference. RTO from recovery initiation to verified usable isolated service. Include keys and configuration recovery without exposing secrets. One successful restore alone does not establish ongoing backup reliability.

## Carryover sources
MSG-05A/B: docs/MSG-05B-PERIMETER.md and prior acceptance evidence. MSG-06: docs/MSG-06.md. MSG-08: docs/MSG-08.md. Review exact source docs in 09A and expand traceability; any additional deferred gate remains OPEN until explicitly resolved.

## Execution policy
Plan first, implementation only after plan review. One bounded package at a time; additive migrations, no rewrite of accepted migrations, fresh isolated databases, no real credentials. Each package records tests, exact SHA, CI run IDs, evidence and unresolved limitations. Do not waive critical/high or carryover gates implicitly. Final MSG-09 acceptance is not permission for MSG-10 live pilot or production.
