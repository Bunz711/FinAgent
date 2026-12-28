"""Reserve RPM capacity per attempt and rotate eligible task owners."""
from alembic import op

revision = "0006_dispatch_budget"
down_revision = "0005_task_trace"


def upgrade():
    op.execute("""
        ALTER TABLE model_policy
        ADD COLUMN reserve_calls integer NOT NULL DEFAULT 6 CHECK (reserve_calls >= 0),
        ADD COLUMN fair_dispatch boolean NOT NULL DEFAULT true
    """)
    op.execute("ALTER TABLE attempts ADD COLUMN reserved_calls integer NOT NULL DEFAULT 0 CHECK (reserved_calls>=0)")
    op.execute("CREATE SEQUENCE dispatch_turn")
    op.execute("ALTER TABLE users ADD COLUMN last_dispatch_turn bigint")
    op.execute("""
        CREATE INDEX tasks_owner_ready ON tasks(owner_id, available_at, created_at, id)
        WHERE status='queued'
    """)


def downgrade():
    op.execute("LOCK TABLE tasks, attempts IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM attempts WHERE reserved_calls>0)
            THEN RAISE EXCEPTION 'Refusing to drop reservation history';
            END IF;
        END $$
    """)
    op.drop_index("tasks_owner_ready")
    op.drop_column("users", "last_dispatch_turn")
    op.execute("DROP SEQUENCE dispatch_turn")
    op.drop_column("attempts", "reserved_calls")
    op.drop_column("model_policy", "fair_dispatch")
    op.drop_column("model_policy", "reserve_calls")
