"""Persist bounded terminal event envelopes before their dead-letter ACK."""

from alembic import op


revision = "0009_terminal_events"
down_revision = "0008_epoch_rollout"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS dead_letter_events (
            event_id uuid PRIMARY KEY,
            consumer text NOT NULL,
            envelope jsonb NOT NULL,
            failure_reason text NOT NULL,
            delivery_attempt integer NOT NULL CHECK (delivery_attempt > 0),
            recorded_at timestamptz NOT NULL DEFAULT now()
        )
    """)
