# MSG-09B evidence — OPEN
Existing PG tests: test_browser_concurrent_logout_switch (one winner, old token denied), test_browser_throttle_concurrent_login, test_real_browser_mutation_roles (six role/assignment cases, replay fail closed), test_ai_review_http (CSRF/Origin). New d6d5a3 test_browser_perimeter_spoofing and a0b81e9 AI endpoint role negatives. Push CI 51690025103 for d6d5a3 was in progress at inspection. Last owner full PG16 372/372 at 10d9e04; new tests not yet verified.
## Required isolated perimeter evidence
Start Uvicorn on loopback/private socket with --no-proxy-headers; reverse proxy fixed Host and strip incoming Forwarded/X-Forwarded-*; test from a separate network namespace that backend port cannot connect, public HTTPS works, spoofed headers do not change app origin or peer identity. Record listener/firewall config and sanitized command output. No production changes.
## Real browser minimum
Use isolated HTTPS fixture and synthetic accounts. Keyboard-only login, tenant switch, draft list/edit/approve/reject/control, logout; visible focus, logical tab order, no traps. At 200% zoom and narrow viewport verify controls reachable, no clipped text. Measure WCAG AA contrast (4.5:1 normal text, 3:1 large text and relevant controls). Emulate prefers-reduced-motion and verify no essential motion. Record browser/version, viewport, screenshots and failures. TestClient is not browser evidence. Not executed in current environment.
## Remaining
Actual foreign-tenant objects and assigned/unassigned positive and negative AI operations, cookie attributes, concurrent HTTP logout/switch, replay DB unchanged, proxy/direct-port and browser evidence. 09A SEC-09-03 and targeted negatives remain OPEN. No merge/live/prod/LLM/WA.

## Additional checkpoint
 eb99d6b: cookie attributes test; push CI 51690316350 in progress when inspected. 8953479: concurrent HTTP logout/tenant switch with same original cookie, old session denial, full outbox snapshot before/after replay. New tests not executed independently. Foreign real objects, actual proxy and browser remain OPEN. No deployment.
