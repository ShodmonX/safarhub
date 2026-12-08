from alembic import op


revision = "0001_raw"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE raw.source_authorizations (
            source_id uuid NOT NULL, subject_ref uuid NOT NULL,
            environment text NOT NULL CHECK (environment IN ('dev', 'test')),
            revision integer NOT NULL CHECK (revision > 0),
            effective_at timestamptz NOT NULL, expires_at timestamptz,
            revoked_at timestamptz,
            purposes text[] NOT NULL CHECK (
                purposes <@ ARRAY['COLLECT', 'PUBLISH', 'CONTACT_RELAY', 'AI_PROCESS']::text[]
            ),
            proof_ref text NOT NULL,
            PRIMARY KEY (source_id, subject_ref, environment),
            CHECK (expires_at IS NULL OR expires_at > effective_at)
        )
    """)
    op.execute("""
        CREATE TABLE raw.message_versions (
            id uuid PRIMARY KEY, source_id uuid NOT NULL, subject_ref uuid NOT NULL,
            message_id text NOT NULL, edit_revision integer NOT NULL CHECK (edit_revision >= 0),
            authorization_revision integer NOT NULL,
            authored_at timestamptz NOT NULL, received_at timestamptz NOT NULL,
            encrypted_content text, content_hash text, revoked_at timestamptz,
            UNIQUE (source_id, message_id, edit_revision)
        )
    """)
    op.execute("""
        CREATE INDEX message_versions_source_subject ON raw.message_versions (source_id, subject_ref)
    """)
    op.execute("""
        CREATE TABLE raw.outbox_events (
            event_id uuid PRIMARY KEY, envelope jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(), published_at timestamptz
        )
    """)
    op.execute("""
        CREATE INDEX outbox_pending ON raw.outbox_events (created_at, event_id)
        WHERE published_at IS NULL
    """)
    op.execute("CREATE TABLE raw.inbox_events (event_id uuid PRIMARY KEY)")
    op.execute("""
        CREATE TABLE raw.erasure_log (
            raw_version_id uuid PRIMARY KEY REFERENCES raw.message_versions (id),
            erased_at timestamptz NOT NULL
        )
    """)
    op.execute("REVOKE ALL ON TABLE raw.alembic_version FROM raw_app")
