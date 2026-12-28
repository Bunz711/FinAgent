"""Task ownership, execution attempts, ordered events and immutable reports."""
from alembic import op

revision = "0001_history"
down_revision = None


def upgrade():
    op.execute("""
    CREATE TABLE users (
        id uuid PRIMARY KEY,
        issuer text NOT NULL,
        subject text NOT NULL,
        UNIQUE (issuer, subject)
    )
    """)
    op.execute("""
    INSERT INTO users (id,issuer,subject)
    VALUES ('00000000-0000-0000-0000-000000000001','local','single-user')
    """)
    op.execute("""
    CREATE TABLE tasks (
        id uuid PRIMARY KEY,
        owner_id uuid NOT NULL REFERENCES users(id),
        idempotency_key text NOT NULL,
        request jsonb NOT NULL,
        status text NOT NULL CHECK (status IN ('queued','running','cancelling','cancelled',
            'completed','partial','insufficient','failed','timed_out')),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        available_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (owner_id,idempotency_key),
        UNIQUE (id,owner_id)
    )
    """)
    op.execute("CREATE INDEX tasks_owner_time ON tasks(owner_id,created_at DESC,id DESC)")
    op.execute("CREATE INDEX tasks_ready ON tasks(available_at,id) WHERE status='queued'")
    op.execute("""
    CREATE TABLE attempts (
        task_id uuid NOT NULL REFERENCES tasks(id),
        attempt_no integer NOT NULL CHECK (attempt_no>0),
        worker text NOT NULL,
        lease_until timestamptz NOT NULL,
        started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        finished_at timestamptz,
        PRIMARY KEY (task_id,attempt_no)
    )
    """)
    op.execute("""
    CREATE UNIQUE INDEX attempts_one_active ON attempts(task_id) WHERE finished_at IS NULL
    """)
    op.execute("""
    CREATE TABLE events (
        task_id uuid NOT NULL REFERENCES tasks(id),
        seq bigint NOT NULL CHECK (seq>0),
        kind text NOT NULL,
        payload jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(task_id,seq)
    )
    """)
    op.execute("""
    CREATE TABLE runs (
        id uuid PRIMARY KEY,
        owner_id uuid REFERENCES users(id),
        task_id uuid,
        attempt_no integer,
        legacy_id text UNIQUE,
        stock_code text,
        company_name text,
        fiscal_year text,
        timestamp text,
        status text,
        report_md text,
        json_data jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        FOREIGN KEY (task_id,owner_id) REFERENCES tasks(id,owner_id),
        FOREIGN KEY (task_id,attempt_no) REFERENCES attempts(task_id,attempt_no) MATCH FULL,
        UNIQUE(task_id,attempt_no),
        CHECK ((owner_id IS NULL AND legacy_id IS NOT NULL AND task_id IS NULL)
            OR (owner_id IS NOT NULL AND legacy_id IS NULL AND status IS NOT NULL))
    )
    """)
    op.execute("CREATE INDEX runs_owner_time ON runs(owner_id,created_at DESC,id DESC)")


def downgrade():
    # Empty rehearsal databases only. A populated database needs a data migration.
    op.execute("LOCK TABLE runs, events, attempts, tasks, users IN ACCESS EXCLUSIVE MODE")
    op.execute("""
    DO $$ BEGIN
      IF EXISTS(SELECT FROM runs) OR EXISTS(SELECT FROM tasks)
         OR EXISTS(SELECT FROM users WHERE id <> '00000000-0000-0000-0000-000000000001')
      THEN RAISE EXCEPTION 'Refusing to drop a populated FinAgent database';
      END IF;
    END $$
    """)
    for name in ("runs","events","attempts","tasks","users"):
        op.drop_table(name)
