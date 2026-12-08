ALTER TABLE admin.operators ADD COLUMN IF NOT EXISTS issuer text;
ALTER TABLE admin.operators ADD COLUMN IF NOT EXISTS subject text;
ALTER TABLE admin.operators ADD COLUMN IF NOT EXISTS version bigint NOT NULL DEFAULT 1;
CREATE UNIQUE INDEX IF NOT EXISTS admin_operator_identity_idx
    ON admin.operators (issuer, subject) WHERE issuer IS NOT NULL AND subject IS NOT NULL;
ALTER TABLE admin.operators DROP CONSTRAINT IF EXISTS admin_identity_pair_check;
ALTER TABLE admin.operators ADD CONSTRAINT admin_identity_pair_check
    CHECK ((issuer IS NULL AND subject IS NULL) OR (issuer IS NOT NULL AND subject IS NOT NULL));
CREATE OR REPLACE FUNCTION admin.prevent_identity_rebind() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.issuer IS NOT NULL AND (NEW.issuer, NEW.subject) IS DISTINCT FROM (OLD.issuer, OLD.subject) THEN
        RAISE EXCEPTION 'operator identity is immutable';
    END IF;
    RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS admin_operator_identity_immutable ON admin.operators;
CREATE TRIGGER admin_operator_identity_immutable BEFORE UPDATE OF issuer, subject ON admin.operators
    FOR EACH ROW EXECUTE FUNCTION admin.prevent_identity_rebind();

CREATE TABLE IF NOT EXISTS admin.role_grants (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username text NOT NULL REFERENCES admin.operators(username) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('SOURCE_ADMIN','ROUTE_EDITOR','REVIEWER','BOOKING_SUPPORT','OPS','RELEASE_APPROVER','AUDITOR','ACCESS_ADMIN')),
    environment text NOT NULL CHECK (environment IN ('dev','test','prod')),
    scope_type text NOT NULL CHECK (scope_type IN ('global','source','route','service')),
    scope_id text NOT NULL,
    granted_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((scope_type = 'global' AND scope_id = '*') OR (scope_type <> 'global' AND scope_id <> '*' AND scope_id <> '')),
    UNIQUE (username, role, environment, scope_type, scope_id)
);
ALTER TABLE admin.role_grants DROP CONSTRAINT IF EXISTS role_grants_environment_check;
DELETE FROM admin.role_grants WHERE environment = 'staging';
DELETE FROM admin.role_grants AS old USING admin.role_grants AS current
WHERE old.environment = 'production' AND current.environment = 'prod'
  AND (old.username, old.role, old.scope_type, old.scope_id) =
      (current.username, current.role, current.scope_type, current.scope_id);
UPDATE admin.role_grants SET environment = 'prod' WHERE environment = 'production';
ALTER TABLE admin.role_grants ADD CONSTRAINT role_grants_environment_check
    CHECK (environment IN ('dev','test','prod'));

CREATE TABLE IF NOT EXISTS admin.operator_environments (
    username text NOT NULL REFERENCES admin.operators(username) ON DELETE CASCADE,
    environment text NOT NULL CHECK (environment IN ('dev','test','prod')),
    provisioned_by text NOT NULL,
    active boolean NOT NULL DEFAULT TRUE,
    version bigint NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (username, environment)
);
ALTER TABLE admin.operator_environments ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT TRUE;
ALTER TABLE admin.operator_environments ADD COLUMN IF NOT EXISTS version bigint NOT NULL DEFAULT 1;
INSERT INTO admin.operator_environments(username, environment, provisioned_by)
SELECT DISTINCT username, environment, 'migration' FROM admin.role_grants ON CONFLICT DO NOTHING;
ALTER TABLE admin.sessions ADD COLUMN IF NOT EXISTS environment text NOT NULL DEFAULT 'dev';
ALTER TABLE admin.sessions DROP CONSTRAINT IF EXISTS sessions_environment_check;
ALTER TABLE admin.sessions ADD CONSTRAINT sessions_environment_check CHECK (environment IN ('dev','test','prod'));

CREATE TABLE IF NOT EXISTS admin.oidc_states (
    state_digest bytea PRIMARY KEY,
    browser_digest bytea NOT NULL,
    nonce text NOT NULL,
    verifier text NOT NULL,
    environment text NOT NULL CHECK (environment IN ('dev','test','prod')),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE admin.oidc_states ADD COLUMN IF NOT EXISTS environment text NOT NULL DEFAULT 'dev';
ALTER TABLE admin.oidc_states DROP CONSTRAINT IF EXISTS oidc_states_environment_check;
ALTER TABLE admin.oidc_states ADD CONSTRAINT oidc_states_environment_check CHECK (environment IN ('dev','test','prod'));
ALTER TABLE admin.oidc_states ADD COLUMN IF NOT EXISTS browser_digest bytea;
DELETE FROM admin.oidc_states WHERE browser_digest IS NULL;
ALTER TABLE admin.oidc_states ALTER COLUMN browser_digest SET NOT NULL;

CREATE TABLE IF NOT EXISTS admin.mutation_keys (
    actor text NOT NULL,
    environment text NOT NULL DEFAULT 'dev' CHECK (environment IN ('dev','test','prod')),
    idempotency_key text NOT NULL,
    request_digest bytea NOT NULL,
    response jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (actor, environment, idempotency_key)
);
ALTER TABLE admin.mutation_keys ADD COLUMN IF NOT EXISTS environment text NOT NULL DEFAULT 'dev';
ALTER TABLE admin.mutation_keys DROP CONSTRAINT IF EXISTS mutation_keys_pkey;
ALTER TABLE admin.mutation_keys ADD CONSTRAINT mutation_keys_pkey PRIMARY KEY (actor, environment, idempotency_key);
ALTER TABLE admin.mutation_keys DROP CONSTRAINT IF EXISTS mutation_keys_environment_check;
ALTER TABLE admin.mutation_keys ADD CONSTRAINT mutation_keys_environment_check CHECK (environment IN ('dev','test','prod'));
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS environment text NOT NULL DEFAULT 'dev';
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS subject_ref text;
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS details jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS actor_ref text;
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS request_ref text;
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS reason_code text;
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS prior_version bigint;
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS new_version bigint;
ALTER TABLE admin.audit_events ADD COLUMN IF NOT EXISTS outcome text NOT NULL DEFAULT 'success';

DROP FUNCTION IF EXISTS admin.read_audit_events(integer);
DROP FUNCTION IF EXISTS admin.read_audit_events(integer, text);
CREATE OR REPLACE FUNCTION admin.read_audit_events(p_limit integer, p_environment text)
RETURNS TABLE (id bigint, action text, username text, subject_ref text, actor_ref text, request_ref text,
               reason_code text, prior_version bigint, new_version bigint, outcome text, details jsonb,
               occurred_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, admin AS $$
    SELECT e.id,
           CASE WHEN e.action IN ('login','logout','login_failed','access_grant','access_revoke','access_disable','access_enable')
                THEN e.action ELSE 'other' END,
           CASE WHEN e.username IN ('operator', 'unknown') THEN e.username ELSE 'operator' END,
           CASE WHEN e.subject_ref ~ '^[a-f0-9]{20}$' THEN e.subject_ref ELSE NULL END,
           CASE WHEN e.actor_ref ~ '^[a-f0-9]{20}$' THEN e.actor_ref ELSE NULL END,
           CASE WHEN e.request_ref ~ '^[a-f0-9]{20}$' THEN e.request_ref ELSE NULL END,
           CASE WHEN e.reason_code ~ '^[a-z][a-z0-9_]{1,39}$' THEN e.reason_code ELSE NULL END,
           CASE WHEN e.prior_version >= 0 THEN e.prior_version ELSE NULL END,
           CASE WHEN e.new_version >= 0 THEN e.new_version ELSE NULL END,
           CASE WHEN e.outcome IN ('success','failure') THEN e.outcome ELSE 'other' END,
           jsonb_strip_nulls(jsonb_build_object(
               'role', CASE WHEN e.details->>'role' IN ('SOURCE_ADMIN','ROUTE_EDITOR','REVIEWER','BOOKING_SUPPORT','OPS','RELEASE_APPROVER','AUDITOR','ACCESS_ADMIN') THEN e.details->>'role' ELSE NULL END,
               'scope_type', CASE WHEN e.details->>'scope_type' IN ('global','source','route','service') THEN e.details->>'scope_type' ELSE NULL END,
               'scope_ref', CASE WHEN e.details->>'scope_ref' ~ '^[a-f0-9]{16}$' THEN e.details->>'scope_ref' ELSE NULL END
           )), e.occurred_at
    FROM admin.audit_events AS e
    WHERE e.environment = p_environment
    ORDER BY e.id DESC
    LIMIT greatest(1, least(p_limit, 200))
$$;
REVOKE ALL ON FUNCTION admin.read_audit_events(integer, text) FROM PUBLIC;

REVOKE ALL ON admin.role_grants, admin.operator_environments, admin.oidc_states, admin.mutation_keys FROM PUBLIC, admin_app;
GRANT SELECT, INSERT, DELETE ON admin.role_grants TO admin_app;
GRANT UPDATE (active, version) ON admin.operators TO admin_app;
GRANT SELECT ON admin.operator_environments TO admin_app;
GRANT UPDATE (active, version) ON admin.operator_environments TO admin_app;
GRANT INSERT, SELECT, DELETE ON admin.oidc_states TO admin_app;
GRANT SELECT, INSERT ON admin.mutation_keys TO admin_app;
GRANT USAGE ON SEQUENCE admin.role_grants_id_seq TO admin_app;
GRANT EXECUTE ON FUNCTION admin.read_audit_events(integer, text) TO admin_app;

-- Seed the local operator's development permissions once. Later migration runs never
-- recreate a grant that an administrator has revoked.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM admin.schema_migrations WHERE version = '002_identity_grants') THEN
        INSERT INTO admin.operator_environments(username, environment, provisioned_by)
        VALUES ('operator', 'dev', 'bootstrap') ON CONFLICT DO NOTHING;
        INSERT INTO admin.role_grants (username, role, environment, scope_type, scope_id, granted_by)
        VALUES
            ('operator', 'SOURCE_ADMIN', 'dev', 'global', '*', 'bootstrap'),
            ('operator', 'ROUTE_EDITOR', 'dev', 'global', '*', 'bootstrap'),
            ('operator', 'REVIEWER', 'dev', 'global', '*', 'bootstrap'),
            ('operator', 'BOOKING_SUPPORT', 'dev', 'global', '*', 'bootstrap'),
            ('operator', 'OPS', 'dev', 'global', '*', 'bootstrap'),
            ('operator', 'RELEASE_APPROVER', 'dev', 'global', '*', 'bootstrap'),
            ('operator', 'AUDITOR', 'dev', 'global', '*', 'bootstrap'),
            ('operator', 'ACCESS_ADMIN', 'dev', 'global', '*', 'bootstrap')
        ON CONFLICT DO NOTHING;
        INSERT INTO admin.schema_migrations (version) VALUES ('002_identity_grants');
    END IF;
END
$$;
