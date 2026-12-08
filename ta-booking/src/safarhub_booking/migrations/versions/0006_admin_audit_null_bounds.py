from alembic import op


revision = "0006_admin_audit_null_bounds"
down_revision = "0005_admin_audit_retention"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE OR REPLACE FUNCTION booking.prune_admin_action_audit(retention_days integer, batch_size integer)
        RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,booking AS $$
        DECLARE removed integer;
        BEGIN
            IF retention_days IS NULL OR retention_days < 30 OR retention_days > 3650
               OR batch_size IS NULL OR batch_size < 1 OR batch_size > 1000 THEN
                RAISE EXCEPTION 'invalid audit retention bounds' USING ERRCODE='22023';
            END IF;
            WITH doomed AS (
                SELECT audit_id FROM booking.admin_action_audit
                WHERE occurred_at < now() - make_interval(days => retention_days)
                ORDER BY occurred_at,audit_id LIMIT batch_size
            )
            DELETE FROM booking.admin_action_audit audit USING doomed
            WHERE audit.audit_id=doomed.audit_id;
            GET DIAGNOSTICS removed = ROW_COUNT;
            RETURN removed;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION booking.prune_admin_action_audit(integer,integer) FROM PUBLIC")
