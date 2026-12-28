"""Read-only SQLite snapshot -> quarantined PostgreSQL runs, in one transaction."""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from psycopg.types.json import Jsonb
from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.storage.postgres import get_engine

COLUMNS = "stock_code,company_name,fiscal_year,timestamp,status,report_md,json_data"


def import_history(path: Path, engine: Engine, *, apply: bool = False) -> dict:
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    inserted = matched = 0
    with closing(sqlite3.connect(uri, uri=True)) as src, engine.begin() as dest:
        src.row_factory = sqlite3.Row
        src.execute("BEGIN")
        count = src.execute("SELECT count(*) FROM runs").fetchone()[0]
        for record in src.execute(f"SELECT run_id AS legacy_id,{COLUMNS} FROM runs"):
            row = dict(record)
            key = row["legacy_id"]
            if not key:
                raise ValueError("Missing legacy run ID")
            row["json_data"] = json.loads(row["json_data"])
            if not isinstance(row["json_data"], dict):
                raise ValueError("Invalid legacy JSON object")
            result = dest.execute(text("""
                INSERT INTO runs(id,legacy_id,stock_code,company_name,fiscal_year,
                                 timestamp,status,report_md,json_data)
                VALUES (:id,:legacy_id,:stock_code,:company_name,:fiscal_year,
                        :timestamp,:status,:report_md,:json_data)
                ON CONFLICT (legacy_id) DO NOTHING RETURNING id
            """), {**row, "id":uuid4(), "json_data":Jsonb(row["json_data"])})
            if result.scalar_one_or_none() is None:
                matched += 1
            else:
                inserted += 1
            actual = dest.execute(text(f"""
                SELECT legacy_id,{COLUMNS} FROM runs
                WHERE legacy_id=:key AND owner_id IS NULL FOR UPDATE
            """), {"key":key}).mappings().one()
            if dict(actual) != row:
                raise ValueError(f"Conflicting legacy record {key}, rollback")
        if inserted + matched != count:
            raise RuntimeError("Row count mismatch")
        if not apply:
            dest.rollback()
    return dict(source=count, inserted=inserted, unchanged=matched, committed=apply)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sqlite", type=Path)
    parser.add_argument("--apply", action="store_true", help="Commit after verification")
    args = parser.parse_args()
    print(import_history(args.sqlite, get_engine(), apply=args.apply))
