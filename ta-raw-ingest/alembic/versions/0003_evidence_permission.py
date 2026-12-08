from alembic import op


revision = "0003_evidence_permission"
down_revision = "0002_runtime_environments"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE raw.message_versions ADD COLUMN permission_ref text")
    op.execute("""
        UPDATE raw.message_versions AS message
        SET permission_ref = grant_record.proof_ref
        FROM raw.source_authorizations AS grant_record
        WHERE message.source_id = grant_record.source_id
          AND message.subject_ref = grant_record.subject_ref
          AND message.authorization_revision = grant_record.revision
    """)
