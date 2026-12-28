"""Bound pending work and snapshot the queue deadline at submission."""
from alembic import op

revision = "0007_queue_limits"
down_revision = "0006_dispatch_budget"


def upgrade():
    op.execute("""
        ALTER TABLE model_policy
        ADD COLUMN queue_timeout_s integer NOT NULL DEFAULT 120 CHECK (queue_timeout_s>0),
        ADD COLUMN pending_limit integer NOT NULL DEFAULT 120 CHECK (pending_limit>0),
        ADD COLUMN owner_pending_limit integer NOT NULL DEFAULT 60 CHECK (owner_pending_limit>0)
    """)
    op.execute("""
        ALTER TABLE tasks ADD COLUMN queue_deadline_at timestamptz,
        ADD COLUMN queue_expired boolean NOT NULL DEFAULT false
            CHECK (NOT queue_expired OR status='timed_out')
    """)
    op.execute("""
        UPDATE tasks SET queue_deadline_at=created_at+interval '120 seconds'
        WHERE status IN ('queued','running','cancelling')
    """)
    op.execute("""
        ALTER TABLE tasks ADD CONSTRAINT queued_requires_deadline
            CHECK (status <> 'queued' OR queue_deadline_at IS NOT NULL)
    """)
    op.execute("""
        CREATE INDEX tasks_deadline ON tasks(queue_deadline_at,id) WHERE status='queued'
    """)
    op.execute("""
        CREATE INDEX tasks_pending ON tasks(owner_id)
        WHERE status IN ('queued','running','cancelling')
    """)


def downgrade():
    op.execute("LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM tasks WHERE queue_deadline_at IS NOT NULL)
            THEN RAISE EXCEPTION 'Refusing to drop queue deadline history';
            END IF;
        END $$
    """)
    op.drop_index("tasks_pending")
    op.drop_index("tasks_deadline")
    op.drop_column("tasks", "queue_expired")
    op.drop_column("tasks", "queue_deadline_at")
    for name in ("owner_pending_limit", "pending_limit", "queue_timeout_s"):
        op.drop_column("model_policy", name)
