"""Track measured model timing separately from admission leases."""
from alembic import op

revision = "0005_task_trace"
down_revision = "0004_model_limits"


def upgrade():
    op.execute("""
        ALTER TABLE model_calls
        ADD COLUMN stage text,
        ADD COLUMN admission_ms double precision CHECK (admission_ms >= 0),
        ADD COLUMN provider_ms double precision CHECK (provider_ms >= 0)
    """)
    op.execute("CREATE INDEX model_task_order ON model_calls(task_id, started_at) WHERE task_id IS NOT NULL")
    op.execute("""
        CREATE TABLE model_denials (
            task_id uuid NOT NULL,
            attempt_no integer NOT NULL,
            stage text,
            reason text NOT NULL,
            admission_ms double precision NOT NULL CHECK (admission_ms >= 0),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (task_id,attempt_no) REFERENCES attempts(task_id,attempt_no)
        )
    """)
    op.execute("CREATE INDEX denials_task ON model_denials(task_id,created_at)")


def downgrade():
    op.execute("LOCK TABLE model_calls, model_denials IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM model_calls WHERE admission_ms IS NOT NULL)
               OR EXISTS (SELECT FROM model_denials)
            THEN RAISE EXCEPTION 'Refusing to drop populated traces';
            END IF;
        END $$
    """)
    op.drop_table("model_denials")
    op.drop_index("model_task_order")
    for column in ("provider_ms", "admission_ms", "stage"):
        op.drop_column("model_calls", column)
