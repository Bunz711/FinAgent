"""Account credentials and revocable server-side sessions."""
from alembic import op

revision = "0002_accounts"
down_revision = "0001_history"


def upgrade():
    op.execute("""
    CREATE TABLE credentials (
        user_id uuid PRIMARY KEY REFERENCES users(id),
        password_hash text NOT NULL,
        role text NOT NULL CHECK (role IN ('user','admin')),
        enabled boolean NOT NULL DEFAULT true
    )
    """)
    op.execute("""
    CREATE TABLE sessions (
        digest bytea PRIMARY KEY,
        user_id uuid NOT NULL REFERENCES credentials(user_id) ON DELETE CASCADE,
        expires_at timestamptz NOT NULL
    )
    """)
    op.execute("CREATE INDEX sessions_user ON sessions(user_id)")
    op.execute("CREATE INDEX sessions_expiry ON sessions(expires_at)")


def downgrade():
    op.execute("LOCK TABLE credentials, sessions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
    DO $$ BEGIN
        IF EXISTS(SELECT FROM credentials)
        THEN RAISE EXCEPTION 'Refusing to drop populated credentials';
        END IF;
    END $$
    """)
    op.drop_table("sessions")
    op.drop_table("credentials")
