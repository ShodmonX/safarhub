from alembic import op


revision = "0007_listener_match_time"
down_revision = "0006_admin_apply_fencing"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE raw.listener_heartbeats ADD COLUMN IF NOT EXISTS matched_at timestamptz")


def downgrade():
    op.execute("ALTER TABLE raw.listener_heartbeats DROP COLUMN IF EXISTS matched_at")
