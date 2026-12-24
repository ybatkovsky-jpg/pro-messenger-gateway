# MSG-02B-2A — WIP
Global app_user and tenant membership, active flags, composite primary key and role check. Migration 003. Self-only SELECT RLS uses transaction-local gateway.user_id from trusted verified identity before tenant context; no SECURITY DEFINER needed. Membership lookup checks both active flags and exact requested tenant. Runtime cannot mutate identity or membership directly. Provisioning is migration/admin-only for now.
## Permission matrix (application actions)
| Action | owner | admin | operator | auditor | service |
|---|---|---|---|---|---|
| tenant.read | yes | yes | no | yes | no |
| conversation.read / message.read | yes | yes | yes | yes | no |
| message.send | yes | yes | yes | no | no |
| account.manage | yes | yes | no | no | no |
| membership.manage | yes | no | no | no | no |
| queue.receive / queue.process | no | no | no | no | yes |
Unknown actions deny. Owner membership management is a permission reservation, not an implemented mutation endpoint. Admin cannot promote users. Operator account-specific assignments are not implemented yet; scope is tenant-wide working actions.
## Trust boundary and remaining gates
The application must supply verified_user_id from authentication middleware, not request headers/body. Authentication middleware and endpoint integration are not present yet. Requested tenant is checked, never trusted as authorization. GUCs and raw runtime SQL are trusted internal primitives, not protection against arbitrary SQL execution; existing tenant_transaction and queue functions remain internal. Current role matrix gates application actions, not raw SQL mutations on existing business tables; auditor SQL write restrictions and authorized repository integration remain open before acceptance. No claim that all authorization paths are enforced.
Tests: real PostgreSQL 16, TEST_DATABASE_URL disposable test admin, python -m pytest -v twice. Role matrix, inactive user/membership, nonmember, cross-tenant, self-only identity reads, direct identity mutation denial and pool reset. Expected 25 tests; CI evidence pending.
Credentials/audit/consent, real APIs, UI and production excluded. No merge before review.
