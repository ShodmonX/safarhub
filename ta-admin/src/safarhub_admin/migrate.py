from __future__ import annotations

import argparse
import os
from pathlib import Path

import psycopg
from psycopg import sql

from .auth import password_hash
from .database import read_secret

MIGRATION_HEAD = "003_driver_review_capability"


def migrate(expected_head: str | None = None) -> None:
    if expected_head is not None and expected_head != MIGRATION_HEAD:
        raise RuntimeError("requested admin migration head is not present in this image")
    environment = os.environ.get("SAFARHUB_ENV")
    if environment not in {"dev", "test", "prod"}:
        raise RuntimeError("SAFARHUB_ENV must be exactly dev, test, or prod")
    admin_dsn = psycopg.conninfo.make_conninfo(
        host=os.environ.get("ADMIN_DB_HOST", "postgres"), dbname="safarhub", user="postgres",
        password=read_secret("postgres_admin"), connect_timeout=3,
    )
    app_password = read_secret("admin_app")
    migrator_password = read_secret("admin_migrator")
    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        for role, password in (("admin_app", app_password), ("admin_migrator", migrator_password)):
            present = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            if not present:
                connection.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
            connection.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
        connection.execute("ALTER ROLE admin_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")
        connection.execute("ALTER ROLE admin_migrator NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")
        connection.execute("CREATE SCHEMA IF NOT EXISTS admin AUTHORIZATION admin_migrator")
        connection.execute("ALTER SCHEMA admin OWNER TO admin_migrator")
        connection.execute("ALTER ROLE admin_app IN DATABASE safarhub SET search_path TO admin, pg_catalog")
        connection.execute("ALTER ROLE admin_migrator IN DATABASE safarhub SET search_path TO admin, pg_catalog")

    migrator_dsn = psycopg.conninfo.make_conninfo(
        host=os.environ.get("ADMIN_DB_HOST", "postgres"), dbname="safarhub", user="admin_migrator",
        password=migrator_password, connect_timeout=3,
    )
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute(Path("/app/migrations/001_admin.sql").read_text())
        password = read_secret("admin_operator_password")
        connection.execute(
            "INSERT INTO admin.operators (username, password_hash, active, scope) "
            "VALUES ('operator', %s, TRUE, ARRAY['dashboard']) "
            "ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash",
            (password_hash(password),),
        )
        connection.execute(Path("/app/migrations/002_identity_grants.sql").read_text())
        connection.execute(Path("/app/migrations/003_driver_review_capability.sql").read_text())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--head", action="store_true", help="print the single admin migration head")
    parser.add_argument("requested_head", nargs="?", help="require this exact head before applying migrations")
    args = parser.parse_args()
    if args.head:
        if args.requested_head:
            parser.error("--head does not accept a requested head")
        print(MIGRATION_HEAD)
        return
    migrate(args.requested_head)


if __name__ == "__main__":
    main()
