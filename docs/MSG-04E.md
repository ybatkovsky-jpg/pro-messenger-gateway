# MSG-04E — lifecycle and delivery receipts (PLAN)
Official documentation reviewed 2026-12-24:
- https://apidocs.bitrix24.ru/api-reference/common/events/on-app-uninstall.html
- https://apidocs.bitrix24.ru/api-reference/events/event-unbind.html
- https://apidocs.bitrix24.ru/api-reference/imopenlines/imconnector/imconnector-unregister.html
- https://apidocs.bitrix24.ru/api-reference/imopenlines/imconnector/imconnector-activate.html
- https://apidocs.bitrix24.ru/api-reference/imopenlines/imconnector/imconnector-send-status-delivery.html
- https://apidocs.bitrix24.ru/api-reference/imopenlines/imconnector/
ONAPPUNINSTALL POST: event, optional event_handler_id, ts, data.LANGUAGE_ID/CLEAN, auth.domain/member_id/application_token/client_endpoint/server_endpoint. No callback OAuth access token in documented example. CLEAN is not authorization to erase Gateway history. PORTAL_DELETED REST error is not an authenticated uninstall callback.
event.unbind: event, handler, event_type online; optional auth_type. imconnector.activate: CONNECTOR, LINE, ACTIVE string "0" to disable (not N). imconnector.unregister: ID. Exact response shapes and limits must be recorded before adapter code.
Delivery direction correction: only Bitrix manager reply delivered to external Telegram, not Telegram inbound to Bitrix. Scope imopenlines, application context. CONNECTOR, LINE, MESSAGES array; item im.chat_id/im.message_id from original event, message.id array of external IDs, message.date Unix seconds, chat.id external chat. HTTP 200 result.SUCCESS true, DATA array; provider can silently skip unknown IM message IDs, so success is request acknowledgement, not per-item proof. Delivery also marks read in Bitrix; no independent Telegram Bot API read evidence. Separate send.status.read not listed in current connector reference; do not implement undocumented method. One item per request is local policy, not provider limit.
04E.1: authenticated uninstall, durable tombstone and local deactivation in one transaction, cancel unsent Bitrix-origin Telegram jobs only, in-flight jobs uncertain/fenced, retain records/audit, prevent stale reinstall/refresh/provisioning. Explicit reactivation policy required. 
04E.2: durable cleanup tasks for exact owned subscriptions/connectors; remote calls outside tx, local tombstone survives errors. OAuth may already be revoked on uninstall; report cleanup unavailable, never pretend success. Prefer authorized pre-uninstall cleanup when possible. No blind retries of ambiguous destructive operations.
04E.3: pin original reply binding/line/connector, derive receipt only from accepted Telegram outbox with provider_message_id and confirmed timestamp; unique receipt per reply, lease/fencing, bounded retry 429/5xx, permanent 4xx failed, timeout uncertain. No receipt for failed/uncertain Telegram sends. Historical route reconstruction must not guess. Mock + PG + TestClient, RLS/grants, redaction, audit rollback, uninstall races and regression.
Baseline 156 tests accepted by owner on 10e5470; CI 51585649456 and 51585657086 verified success. Plan only; no runtime changes or new tests. CRM, live, production excluded; merge HOLD.

## Regression evidence (2026-12-24)
Owner-reported PostgreSQL 16 and CI:
- 3d686ceec35b3a491feb494c75c6744dd95a534e: 170/170; push 51587477952, PR 51587485475 success.
- 7fadca334e1ac4efa600d88839426965d2168e00: 173/173; push 51587920716, PR 51587928551 success.
- be538d4d6f6b88822bb146f244a2c36cfd2a830b: 175/175; push 51588570067, PR 51588577855 success. Terminal API and 011→013 upgrade accepted by owner.
- 97895fb3b21bd5a48bd22cc39df073347c7d22d7: expected 177 tests; actual CI and two sequential PG16 runs pending.

Official contract reviewed 2026-12-24: https://apidocs.bitrix24.ru/api-reference/events/event-unbind.html (result.count integer; zero is not positive deletion confirmation), https://apidocs.bitrix24.ru/api-reference/imopenlines/imconnector/ (activate boolean, unregister nested result boolean), https://apidocs.bitrix24.ru/settings/app-uninstallation.html (pre-register ONAPPUNINSTALL; REST access lost after removal), https://apidocs.bitrix24.ru/api-reference/common/events/on-app-uninstall.html . Cleanup unavailable is not success. No blind destructive retries.

subscribe_uninstall is an explicit authorized operation after reply subscription exists; no automatic installation hook. Stores exact handler, uses event.get/bind and nonce/reservation fence. Cleanup unbinds both event identities. Mock test and populated receipt RLS test added. Migration 013 amended within unmerged PR; use fresh disposable DB for final runs, not previously migrated DB (checksum changes). No live calls. Merge HOLD, CRM HOLD. Final acceptance pending actual evidence.
