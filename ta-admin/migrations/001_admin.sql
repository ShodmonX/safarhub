CREATE TABLE IF NOT EXISTS admin.schema_migrations (
    version text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON admin.schema_migrations FROM admin_app;

CREATE TABLE IF NOT EXISTS admin.operators (
    username text PRIMARY KEY,
    password_hash text NOT NULL,
    active boolean NOT NULL DEFAULT TRUE,
    scope text[] NOT NULL DEFAULT ARRAY[]::text[],
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS admin.sessions (
    session_digest bytea PRIMARY KEY,
    username text NOT NULL REFERENCES admin.operators(username) ON DELETE CASCADE,
    csrf_token text NOT NULL,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS admin_sessions_expiry_idx ON admin.sessions (expires_at);

CREATE TABLE IF NOT EXISTS admin.audit_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    action text NOT NULL,
    username text NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL ON admin.audit_events FROM admin_app;
GRANT USAGE ON SCHEMA admin TO admin_app;
GRANT SELECT ON admin.operators TO admin_app;
GRANT SELECT, INSERT, DELETE ON admin.sessions TO admin_app;
GRANT INSERT ON admin.audit_events TO admin_app;
GRANT USAGE ON SEQUENCE admin.audit_events_id_seq TO admin_app;

INSERT INTO admin.schema_migrations (version) VALUES ('001_admin') ON CONFLICT DO NOTHING;
