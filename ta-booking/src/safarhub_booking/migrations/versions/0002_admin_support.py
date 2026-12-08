from alembic import op


revision = "0002_admin_support"
down_revision = "0001_booking"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE booking.admin_action_audit (
            audit_id uuid PRIMARY KEY,
            actor_ref text NOT NULL,
            action text NOT NULL CHECK (action IN ('DISPUTE_OPENED','DRIVER_PROOF_REVIEWED')),
            target_ref text NOT NULL,
            expected_version integer,
            new_version integer,
            reason_code text NOT NULL,
            occurred_at timestamptz NOT NULL DEFAULT now()
        );
    """)
