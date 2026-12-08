from pathlib import Path

from alembic import context
from sqlalchemy import URL, create_engine
from sqlalchemy.pool import NullPool


database = URL.create(
    "postgresql+psycopg",
    username="raw_migrator",
    password=Path("/run/secrets/raw_migrator").read_text().strip(),
    host="postgres",
    database="safarhub",
)
engine = create_engine(database, poolclass=NullPool)
with engine.connect() as connection:
    context.configure(connection=connection, version_table_schema="raw", transactional_ddl=True)
    with context.begin_transaction():
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(74566002)")
        context.run_migrations()
