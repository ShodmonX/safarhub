from alembic import op


revision = "0004_driver_proof_decisions"
down_revision = "0003_driver_review_staging"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE booking.driver_challenges
          ADD COLUMN review_state text NOT NULL DEFAULT 'LEGACY_APPROVED'
          CHECK (review_state IN ('LEGACY_APPROVED','PENDING','APPROVED','REJECTED'))
    """)
    op.execute("""
        ALTER TABLE booking.driver_review_stages
          ADD COLUMN decision text NOT NULL DEFAULT 'APPROVE'
          CHECK (decision IN ('APPROVE','REJECT'))
    """)
