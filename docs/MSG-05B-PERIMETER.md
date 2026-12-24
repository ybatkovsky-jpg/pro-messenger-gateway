# MSG-05B.6 perimeter contract (pending acceptance)

Browser origin is a fixed HTTPS origin. TrustedHostMiddleware rejects other Host values. Origin checks are independent of forwarded headers.

For the isolated pilot, terminate TLS at a controlled reverse proxy; bind Uvicorn to loopback or a private socket, deny direct external access, and start with `--no-proxy-headers`. Strip inbound Forwarded, X-Forwarded-For, X-Forwarded-Host and X-Forwarded-Proto at the edge; set Host to the configured origin. With proxy headers disabled the IP throttle uses the proxy peer address and is shared across clients; this is deliberately conservative, not a per-client rate limit. Do not enable wildcard forwarded-allow-ips. Any future per-client IP forwarding requires an explicit trusted proxy allowlist and separate spoofing tests.

Session contract proposal: a request authorized before logout/switch may finish in the original tenant; subsequent authorization using the revoked token must fail. This is not a guarantee of cancellation of an already authorized mutation. Owner review and concurrent HTTP/DB evidence are required before acceptance.

No deployment performed. Browser keyboard/zoom/contrast/reduced-motion evidence, full role matrix, CI and two exact-SHA PostgreSQL runs remain mandatory. Merge HOLD.
