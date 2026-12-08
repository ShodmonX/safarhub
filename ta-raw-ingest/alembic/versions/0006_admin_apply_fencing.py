from alembic import op


revision = "0006_admin_apply_fencing"
down_revision = "0005_admin_controls"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE raw.admin_import_previews ADD COLUMN source_proof_ref text")
    op.execute("ALTER TABLE raw.source_authorizations ADD COLUMN collection_epoch timestamptz NOT NULL DEFAULT now()")
    op.execute("UPDATE raw.source_authorizations SET collection_epoch=effective_at")
    op.execute("UPDATE raw.source_authorizations SET collection_epoch='1900-01-01T00:00:00Z' WHERE collection_epoch='-infinity'")
    op.execute("ALTER TABLE raw.message_versions ADD COLUMN collection_epoch timestamptz DEFAULT now()")
    op.execute("ALTER TABLE raw.listener_heartbeats ADD COLUMN IF NOT EXISTS matched_at timestamptz")
    op.execute("""
        UPDATE raw.message_versions m SET collection_epoch=g.collection_epoch
        FROM raw.source_authorizations g
        WHERE g.source_id=m.source_id AND g.subject_ref=m.subject_ref
    """)
    op.execute("UPDATE raw.message_versions SET collection_epoch='1900-01-01T00:00:00Z' WHERE collection_epoch='-infinity'")
    op.execute("ALTER TABLE raw.message_versions ALTER COLUMN collection_epoch SET NOT NULL")
    op.execute("""
        CREATE OR REPLACE FUNCTION raw.inherit_message_collection_epoch() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,raw AS $$
        DECLARE current_epoch timestamptz;
        BEGIN
            SELECT collection_epoch INTO current_epoch FROM raw.source_authorizations
            WHERE source_id=NEW.source_id AND subject_ref=NEW.subject_ref AND proof_ref=NEW.permission_ref;
            IF current_epoch IS NOT NULL THEN NEW.collection_epoch=current_epoch; END IF;
            RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER message_versions_collection_epoch BEFORE INSERT ON raw.message_versions
        FOR EACH ROW EXECUTE FUNCTION raw.inherit_message_collection_epoch()
    """)
    op.execute("""
        CREATE TABLE raw.admin_import_applies (
            environment text NOT NULL, actor_ref uuid NOT NULL, idempotency_key text NOT NULL,
            request_digest text NOT NULL, preview_id uuid NOT NULL REFERENCES raw.admin_import_previews(preview_id),
            import_id uuid NOT NULL, response jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(environment,actor_ref,idempotency_key), UNIQUE(preview_id)
        )
    """)


def downgrade():
    op.execute("DROP TABLE raw.admin_import_applies")
    op.execute("DROP TRIGGER IF EXISTS message_versions_collection_epoch ON raw.message_versions")
    op.execute("DROP FUNCTION IF EXISTS raw.inherit_message_collection_epoch()")
    op.execute("ALTER TABLE raw.message_versions DROP COLUMN collection_epoch")
    op.execute("ALTER TABLE raw.source_authorizations DROP COLUMN collection_epoch")
    op.execute("ALTER TABLE raw.listener_heartbeats DROP COLUMN IF EXISTS matched_at")
    op.execute("ALTER TABLE raw.admin_import_previews DROP COLUMN source_proof_ref")
