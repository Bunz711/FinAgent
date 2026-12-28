"""Immutable public filing versions and physical PDF pages."""
from alembic import op

revision = "0008_filings"
down_revision = "0007_queue_limits"


def upgrade():
    op.execute("""
        CREATE TABLE filings (
            id uuid PRIMARY KEY,
            code text NOT NULL CHECK (code ~ '^[0-9]{6}$'),
            report_year integer NOT NULL CHECK (report_year BETWEEN 1000 AND 9999),
            kind text NOT NULL CHECK (kind IN ('annual','summary')),
            revision integer NOT NULL CHECK (revision > 0),
            source_url text NOT NULL,
            disclosed_on date,
            sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            page_count integer NOT NULL CHECK (page_count > 0),
            imported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE(code,report_year,kind,revision),
            UNIQUE(code,report_year,kind,sha256)
        )
    """)
    op.execute("""
        CREATE TABLE filing_pages (
            filing_id uuid NOT NULL REFERENCES filings(id),
            page integer NOT NULL CHECK (page > 0),
            body text NOT NULL,
            PRIMARY KEY(filing_id,page)
        )
    """)


def downgrade():
    op.execute("LOCK TABLE filings IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM filings) THEN
                RAISE EXCEPTION 'Refusing to drop filing history';
            END IF;
        END $$
    """)
    op.drop_table("filing_pages")
    op.drop_table("filings")
