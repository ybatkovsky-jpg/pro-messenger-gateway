DO $$ BEGIN
 PERFORM pg_advisory_xact_lock(718202603);
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gateway_browser_auth') THEN
 CREATE ROLE gateway_browser_auth NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB;
 END IF;
END $$;
CREATE TABLE login_credential (
 user_id uuid PRIMARY KEY REFERENCES app_user(id),
 login text NOT NULL UNIQUE CHECK(length(login) BETWEEN 1 AND 128 AND login=lower(login)),
 password_hash text NOT NULL CHECK(password_hash LIKE '$argon2id$%'),
 changed_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE browser_session (
 verifier bytea PRIMARY KEY CHECK(octet_length(verifier)=32),
 user_id uuid REFERENCES app_user(id),
 tenant_id uuid,
 csrf_hash bytea NOT NULL CHECK(octet_length(csrf_hash)=32),
 created_at timestamptz NOT NULL DEFAULT now(),
 last_seen_at timestamptz NOT NULL DEFAULT now(),
 revoked_at timestamptz,
 FOREIGN KEY(tenant_id,user_id) REFERENCES membership(tenant_id,user_id),
 CHECK(user_id IS NOT NULL OR tenant_id IS NULL)
);
CREATE TABLE login_throttle (
 bucket bytea PRIMARY KEY CHECK(octet_length(bucket)=32),
 window_start timestamptz NOT NULL,
 failures integer NOT NULL CHECK(failures>=0)
);
CREATE TABLE auth_audit (
 id uuid PRIMARY KEY,
 user_id uuid REFERENCES app_user(id),
 action text NOT NULL CHECK(action IN ('login','logout','tenant.switch','session.revoke','provision')),
 result text NOT NULL CHECK(result IN ('success','denied','failed')),
 request_id uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON login_credential,browser_session,login_throttle,auth_audit FROM PUBLIC,gateway_runtime;
GRANT SELECT ON login_credential TO gateway_browser_auth;
GRANT SELECT,INSERT,UPDATE ON browser_session,login_throttle TO gateway_browser_auth;
GRANT INSERT ON auth_audit TO gateway_browser_auth;
-- Browser auth role has no direct membership bypass. A narrowly scoped identity
-- resolver and provisioning path will be added after grant review.
