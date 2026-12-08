from alembic import op


revision = "0005_admin_controls"
down_revision = "0004_mtproto_consent"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE raw.admin_import_previews (
            preview_id uuid PRIMARY KEY, environment text NOT NULL,
            actor_ref uuid NOT NULL, source_id uuid NOT NULL,
            payload_hash text NOT NULL, entries jsonb NOT NULL,
            idempotency_key text NOT NULL, import_id uuid, reason text NOT NULL,
            expires_at timestamptz NOT NULL, consumed_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE UNIQUE INDEX raw_import_idempotency ON raw.admin_import_previews "
               "(environment,actor_ref,idempotency_key)")
    op.execute("""
        CREATE TABLE raw.admin_audit (
            audit_id uuid PRIMARY KEY, environment text NOT NULL, actor_ref uuid NOT NULL,
            target_ref uuid NOT NULL, source_id uuid NOT NULL, action text NOT NULL,
            reason_code text NOT NULL, reason text NOT NULL, prior_revision integer, new_revision integer,
            import_id uuid, idempotency_key text NOT NULL, request_digest text NOT NULL,
            occurred_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE UNIQUE INDEX raw_admin_audit_idempotency ON raw.admin_audit "
               "(environment,actor_ref,idempotency_key)")
    op.execute("""
        CREATE TABLE raw.listener_heartbeats (
            source_id uuid PRIMARY KEY, received_at timestamptz NOT NULL,
            event_count bigint NOT NULL DEFAULT 0 CHECK (event_count >= 0)
        )
    """)
