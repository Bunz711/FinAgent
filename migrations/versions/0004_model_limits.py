"""One shared model pool for all account-mode processes."""
from alembic import op

revision = "0004_model_limits"
down_revision = "0003_dispatch"


def upgrade():
    op.execute("""
        CREATE TABLE model_policy (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            concurrency integer NOT NULL DEFAULT 6 CHECK (concurrency>0),
            owner_concurrency integer NOT NULL DEFAULT 4 CHECK (owner_concurrency>0),
            rpm integer NOT NULL DEFAULT 60 CHECK (rpm>0),
            calls_per_analysis integer NOT NULL DEFAULT 24 CHECK (calls_per_analysis>0),
            blocked_until timestamptz
        )
    """)
    op.execute("INSERT INTO model_policy DEFAULT VALUES")
    op.execute("""
        CREATE TABLE model_calls (
            id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES users(id),
            analysis_id uuid NOT NULL, task_id uuid, attempt_no integer,
            model text NOT NULL, started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            lease_until timestamptz NOT NULL, finished_at timestamptz,
            outcome text NOT NULL CHECK (outcome IN ('active','ok','error','limited','expired')),
            input_tokens bigint, output_tokens bigint,
            FOREIGN KEY(task_id,owner_id) REFERENCES tasks(id,owner_id),
            FOREIGN KEY(task_id,attempt_no) REFERENCES attempts(task_id,attempt_no) MATCH FULL
        )
    """)
    op.execute("CREATE INDEX model_recent ON model_calls(started_at)")
    op.execute("CREATE INDEX model_analysis ON model_calls(analysis_id)")
    op.execute("CREATE INDEX model_active ON model_calls(lease_until) WHERE outcome='active'")


def downgrade():
    op.execute("LOCK TABLE model_calls IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM model_calls)
            THEN RAISE EXCEPTION 'Refusing to drop model usage history';
            END IF;
        END $$
    """)
    op.drop_table("model_calls")
    op.drop_table("model_policy")
