from alembic import op


revision = "0008_epoch_rollout"
down_revision = "0007_listener_match_time"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE raw.source_authorizations ADD COLUMN IF NOT EXISTS collection_epoch timestamptz")
    op.execute("UPDATE raw.source_authorizations SET collection_epoch=effective_at WHERE collection_epoch IS NULL")
    op.execute("UPDATE raw.source_authorizations SET collection_epoch='1900-01-01T00:00:00Z' WHERE collection_epoch='-infinity'")
    op.execute("ALTER TABLE raw.source_authorizations ALTER COLUMN collection_epoch SET DEFAULT now()")
    op.execute("ALTER TABLE raw.source_authorizations ALTER COLUMN collection_epoch SET NOT NULL")

    op.execute("ALTER TABLE raw.message_versions ADD COLUMN IF NOT EXISTS collection_epoch timestamptz")
    op.execute("""
        UPDATE raw.message_versions m SET collection_epoch=g.collection_epoch
        FROM raw.source_authorizations g
        WHERE m.collection_epoch IS NULL AND g.source_id=m.source_id AND g.subject_ref=m.subject_ref
          AND g.proof_ref=m.permission_ref AND m.received_at>=g.collection_epoch
    """)
    op.execute("UPDATE raw.message_versions SET collection_epoch='1900-01-01T00:00:00Z' WHERE collection_epoch='-infinity'")
    # Preserve unmatched historical rows as permanently non-current instead of aborting the upgrade.
    op.execute("UPDATE raw.message_versions SET collection_epoch='1900-01-01T00:00:00Z' WHERE collection_epoch IS NULL")
    op.execute("ALTER TABLE raw.message_versions ALTER COLUMN collection_epoch SET DEFAULT now()")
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
    op.execute("DROP TRIGGER IF EXISTS message_versions_collection_epoch ON raw.message_versions")
    op.execute("""
        CREATE TRIGGER message_versions_collection_epoch BEFORE INSERT ON raw.message_versions
        FOR EACH ROW EXECUTE FUNCTION raw.inherit_message_collection_epoch()
    """)


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS message_versions_collection_epoch ON raw.message_versions")
    op.execute("DROP FUNCTION IF EXISTS raw.inherit_message_collection_epoch()")
    op.execute("ALTER TABLE raw.message_versions DROP COLUMN IF EXISTS collection_epoch")
    op.execute("ALTER TABLE raw.source_authorizations DROP COLUMN IF EXISTS collection_epoch")
