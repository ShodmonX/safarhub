import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo


class SecretDsn(str):
    def __repr__(self):
        return "<booking test database>"


@pytest.fixture
def database():
    admin_dsn = os.environ.get("BOOKING_TEST_ADMIN_DSN")
    if not admin_dsn:
        secret = Path("/run/secrets/postgres_admin")
        if not secret.exists():
            pytest.fail("Use Docker Compose tools or set BOOKING_TEST_ADMIN_DSN")
        admin_dsn = make_conninfo(
            host="postgres", dbname="postgres", user="postgres", password=secret.read_text().strip(),
        )
    database_name = f"booking_test_{uuid4().hex}"
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
        try:
            yield SecretDsn(make_conninfo(admin_dsn, dbname=database_name))
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database_name)))
