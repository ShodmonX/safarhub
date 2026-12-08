REVOKE CREATE ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA IF NOT EXISTS raw AUTHORIZATION raw_migrator;
CREATE SCHEMA IF NOT EXISTS trip;

GRANT USAGE ON SCHEMA raw TO raw_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA raw TO raw_app;
DO $$
BEGIN
    IF to_regclass('raw.alembic_version') IS NOT NULL THEN
        REVOKE ALL ON TABLE raw.alembic_version FROM raw_app;
    END IF;
END
$$;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA raw TO raw_app;
ALTER DEFAULT PRIVILEGES FOR ROLE raw_migrator IN SCHEMA raw
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO raw_app;
ALTER DEFAULT PRIVILEGES FOR ROLE raw_migrator IN SCHEMA raw
  GRANT USAGE ON SEQUENCES TO raw_app;
ALTER ROLE raw_app IN DATABASE safarhub SET search_path TO raw, pg_catalog;
ALTER ROLE raw_migrator IN DATABASE safarhub SET search_path TO raw, pg_catalog;

CREATE SCHEMA IF NOT EXISTS catalog AUTHORIZATION catalog_migrator;
GRANT USAGE ON SCHEMA catalog TO catalog_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA catalog TO catalog_app;
ALTER DEFAULT PRIVILEGES FOR ROLE catalog_migrator IN SCHEMA catalog
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO catalog_app;
ALTER ROLE catalog_app IN DATABASE safarhub SET search_path TO catalog, pg_catalog;
ALTER ROLE catalog_migrator IN DATABASE safarhub SET search_path TO catalog, pg_catalog;

CREATE SCHEMA IF NOT EXISTS booking AUTHORIZATION booking_migrator;

CREATE SCHEMA IF NOT EXISTS admin AUTHORIZATION admin_migrator;
GRANT USAGE ON SCHEMA admin TO admin_app;
ALTER ROLE admin_app IN DATABASE safarhub SET search_path TO admin, pg_catalog;
ALTER ROLE admin_migrator IN DATABASE safarhub SET search_path TO admin, pg_catalog;
ALTER DEFAULT PRIVILEGES FOR ROLE admin_migrator IN SCHEMA admin
  REVOKE SELECT ON TABLES FROM admin_app;
ALTER DEFAULT PRIVILEGES FOR ROLE admin_migrator IN SCHEMA admin
  REVOKE USAGE ON SEQUENCES FROM admin_app;
