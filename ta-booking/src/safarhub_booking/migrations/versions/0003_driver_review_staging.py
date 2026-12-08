from alembic import op


revision = "0003_driver_review_staging"
down_revision = "0002_admin_support"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE booking.driver_review_stages (
            challenge_id uuid NOT NULL REFERENCES booking.driver_challenges,
            reviewed_revision integer NOT NULL,
            actor_ref text NOT NULL,
            reason_code text NOT NULL,
            proof_fingerprint bytea NOT NULL,
            reviewed_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(challenge_id,reviewed_revision)
        )
    """)
