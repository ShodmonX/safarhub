from alembic import op


revision = "0004_mtproto_consent"
down_revision = "0003_evidence_permission"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE raw.source_authorizations ADD COLUMN ai_proof_ref text")
    op.execute("ALTER TABLE raw.message_versions ALTER COLUMN edit_revision TYPE bigint")
