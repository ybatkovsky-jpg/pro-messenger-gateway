# MSG-06 MAX feasibility — 2026-12-25
Decision: feasible for mock-only implementation after owner GO; live HOLD. Official sources: https://dev.max.ru/docs-api ; https://dev.max.ru/docs-api/methods/POST/subscriptions/ ; https://dev.max.ru/docs-api/methods/POST/messages ; https://dev.max.ru/docs-api/objects/Update ; https://dev.max.ru/docs/chatbots/bots-coding/prepare .
Use platform-api2.max.ru, verified TLS including required trusted CA, Authorization token, GET /me, POST /messages, POST/GET/DELETE subscriptions. HTTPS 443 unique endpoint per bot, mandatory secret header locally, durable commit before 200 within 30s. Provider retries up to 10, unsubscribe after 8h failure. Rate limit 30 rps overall and 2/s per dialog. No first-contact promise.
06A contract: encrypted credentials, opaque installation, tenant/account isolation, text-only inbound message_created, bot/self suppression, dedupe account+event type+message.body.mid with canonical payload conflict quarantine; bot_started is not marketing consent. 06B mock ingress/materialize and outbound worker with provider-specific claim, active/generation fence, accepted only validated message.body.mid; 400/401/403 permanent, ambiguous timeout/5xx uncertain, 429 retry only on confirmed rejection, bounded backoff. No assumed remote idempotency. 06C mock roundtrip, concurrent duplicates, rollback, revocation, cross-tenant denial, rate limiting, no network CI. Separate Bitrix route generalization requires explicit design. 06D live sandbox requires owner-controlled verified bot/token via secret store, test user initiated dialogue, HTTPS domain and separate GO. No dedicated sandbox availability verified. No code before GO.

## Implementation evidence (partial)
- Migration 021 and mock ingress/materializer implemented; owner reported 346/346 after fixture correction 3e192e7.
- Provider-specific claim and mock worker: 82158b8; legacy test adjustment 02f2d31 reported targeted PASS by owner.
- PG roundtrip matrix: 92f54b05de572fe00c7fd745c18b8f5f51c6b1e6. Eight outcomes, concurrent duplicate, conflict, revoke, no external transport. Execution pending.
- OPEN: atomic provisioning, cross-tenant/rollback evidence, rate limits, concurrent claim/finalization, final regression. 429 remains uncertain absent confirmed rejection. No live/sandbox/WhatsApp/merge authorization.


## Migration 022 checkpoint
- Exact SHA 4704e5e4ac3401b27d2a22bf7afc2696361906d6: owner-reported PostgreSQL 16 355/355 PASS; independently verified push CI 51681421833 and PR CI 51681426920 success.
- Concurrent claim/finalization test added at 53f9f73af36bf782092e57a0e11b60fb6c359e30; execution pending.
- Rate reservations limit claims, not actual HTTP start times; account-wide saturation and timing evidence remain OPEN. Final regression twice and review HOLD. Live/sandbox/WA/production/merge HOLD.


## Final acceptance
Owner accepted mock-only scope at 4c0ac660d144e7e71f4827f9bee85e6d664b191c. PostgreSQL 16 twice 356/356 PASS (owner evidence); independently verified push 51682002978 and PR 51682009929 success. PR #20 merged with explicit owner GO at 07a5dd31fb02e95609fd2540f974ac60deef28a6. MSG-09 must verify account-wide 30 rps saturation and actual HTTP-start timing (claim reservations alone are insufficient), concurrent load and operational perimeter. No live MAX validation, no sandbox or production approval. MSG-07 remains HOLD/NO-GO pending official eligibility.
