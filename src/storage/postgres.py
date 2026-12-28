"""Synchronous PostgreSQL history adapter. One pool per process, short transactions."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID

from psycopg.types.json import Jsonb
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL, make_url

LOCAL_USER = UUID(int=1)
SUMMARY = "id::text AS run_id, stock_code, company_name, fiscal_year, timestamp, status"


def database_url() -> URL:
    value = os.environ.get("FINAGENT_DATABASE_URL", "").strip()
    if not value:
        raise ValueError("FINAGENT_DATABASE_URL is required")
    url = make_url(value)
    if url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError("Expected a PostgreSQL URL")
    return url.set(drivername="postgresql+psycopg")


@lru_cache(maxsize=1)
def pooled_engine(url: URL, pid: int) -> Engine:
    return create_engine(url, pool_size=5, max_overflow=2, pool_timeout=5,
                         pool_pre_ping=True, hide_parameters=True)


def get_engine() -> Engine:
    return pooled_engine(database_url(), os.getpid())


class PostgresHistory:
    def __init__(self, engine: Engine, owner: UUID):
        self.engine = engine
        self.owner = owner

    def save_run(self, wm, report_md: str, status: str) -> str:
        ed = wm.extracted_data
        rid = UUID(wm.metadata.run_id)
        with self.engine.begin() as db:
            db.execute(text("""
                INSERT INTO runs(id,owner_id,stock_code,company_name,fiscal_year,
                                 timestamp,status,report_md,json_data)
                VALUES (:id,:owner,:code,:company,:year,:ts,:status,:md,:data)
            """), dict(id=rid, owner=self.owner, code=ed.stock_code, company=ed.company_name,
                       year=ed.fiscal_year, ts=datetime.now(timezone.utc).isoformat(),
                       status=status, md=report_md, data=Jsonb(wm.to_dict())))
        return str(rid)

    def list_runs(self, limit=50):
        with self.engine.connect() as db:
            rows = db.execute(text(f"""
                SELECT {SUMMARY} FROM runs WHERE owner_id=:owner
                ORDER BY created_at DESC,id DESC LIMIT :limit
            """), {"owner": self.owner, "limit": limit})
            return [dict(row) for row in rows.mappings()]

    def get_run(self, run_id: str):
        try:
            rid = UUID(run_id)
        except ValueError:
            return None
        with self.engine.connect() as db:
            row = db.execute(text(f"""
                SELECT {SUMMARY},report_md,json_data FROM runs
                WHERE owner_id=:owner AND id=:id
            """), {"owner": self.owner, "id": rid}).mappings().one_or_none()
            return dict(row) if row is not None else None

    def delete_run(self, run_id: str):
        try:
            rid = UUID(run_id)
        except ValueError:
            return False
        with self.engine.begin() as db:
            return db.execute(text("DELETE FROM runs WHERE owner_id=:owner AND id=:id"),
                              {"owner": self.owner, "id": rid}).rowcount == 1
