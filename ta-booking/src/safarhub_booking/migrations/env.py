from alembic import context

connection = context.config.attributes["connection"]
connection.exec_driver_sql("SELECT pg_advisory_xact_lock(74566013)")
if connection.exec_driver_sql("SELECT to_regnamespace('booking')").scalar_one() is None:
    connection.exec_driver_sql("CREATE SCHEMA booking")
context.configure(connection=connection, version_table_schema="booking", transactional_ddl=True)
with context.begin_transaction():
    context.run_migrations()
