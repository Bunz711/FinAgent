"""Fence task publication and distinguish potentially billable work."""
from alembic import op

revision = "0003_dispatch"
down_revision = "0002_accounts"


def upgrade():
    # Older unfinished attempts have unknown billing state. Never replay them.
    op.execute("ALTER TABLE attempts ADD COLUMN execution_started_at timestamptz")
    op.execute("UPDATE attempts SET execution_started_at=started_at")
    op.execute("CREATE UNIQUE INDEX runs_one_task ON runs(task_id) WHERE task_id IS NOT NULL")
    op.execute("CREATE INDEX attempts_live ON attempts(lease_until) WHERE finished_at IS NULL")


def downgrade():
    op.execute("LOCK TABLE tasks, attempts IN ACCESS EXCLUSIVE MODE")
    op.execute("""
    DO $$ BEGIN
        IF EXISTS(SELECT FROM tasks WHERE status IN ('queued','running','cancelling'))
        THEN RAISE EXCEPTION 'Refusing downgrade with pending work';
        END IF;
    END $$
    """)
    op.drop_index("attempts_live")
    op.drop_index("runs_one_task")
    op.drop_column("attempts", "execution_started_at")
