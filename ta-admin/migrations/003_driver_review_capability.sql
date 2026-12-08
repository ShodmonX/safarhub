-- Local development operators receive driver proof review as a separate capability.
-- Hosted environments must grant it explicitly through the scoped access workflow.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM admin.schema_migrations WHERE version='003_driver_review_capability') THEN
        INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by)
        SELECT 'operator','BOOKING_SUPPORT','dev','service','booking.driver_review','bootstrap'
        WHERE EXISTS (SELECT 1 FROM admin.operators WHERE username='operator')
        ON CONFLICT DO NOTHING;
        INSERT INTO admin.schema_migrations(version) VALUES ('003_driver_review_capability');
    END IF;
END
$$;
