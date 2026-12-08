from alembic import op


revision = "0002_runtime_environments"
down_revision = "0001_raw"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE raw.source_authorizations DROP CONSTRAINT source_authorizations_environment_check")
    op.execute(
        "ALTER TABLE raw.source_authorizations ADD CONSTRAINT source_authorizations_environment_check "
        "CHECK (environment IN ('dev', 'test', 'prod'))"
    )
