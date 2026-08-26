"""
分析历史持久化 — SQLite run_store（功能 v4.0.1+）。

每次分析完成后保存 WorkingMemory 全量 JSON + Markdown 报告，
支持列表查询、按 run_id 取回与删除，用于报告追溯、跨期对比与批量查看。

存储位置: data/analysis_history.db（首次写入自动建表）
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

_DB_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "analysis_history.db"
_LOCK = threading.Lock()


def _connect() -> sqlite3.Connection:
    os.makedirs(_DB_PATH.parent, exist_ok=True)
    conn = sqlite3.connect(str(_DB_PATH), timeout=10)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            run_id      TEXT PRIMARY KEY,
            stock_code  TEXT,
            company_name TEXT,
            fiscal_year TEXT,
            timestamp   TEXT,
            status      TEXT,
            report_md   TEXT,
            json_data   TEXT
        )
    """)
    return conn


def save_run(wm, report_md: str = "", status: str = "complete") -> str:
    """
    保存一次分析记录，返回 run_id。
    失败只告警不抛出——历史持久化不应拖垮分析管线。
    """
    run_id = getattr(wm.metadata, "run_id", "") or "?"
    try:
        payload = {
            "run_id": run_id,
            "stock_code": wm.extracted_data.stock_code or "",
            "company_name": wm.extracted_data.company_name or "",
            "fiscal_year": wm.extracted_data.fiscal_year or "",
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "status": status,
            "report_md": report_md or "",
            "json_data": json.dumps(wm.to_dict(), ensure_ascii=False),
        }
        with _LOCK:
            conn = _connect()
            conn.execute(
                "INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?)",
                (payload["run_id"], payload["stock_code"], payload["company_name"],
                 payload["fiscal_year"], payload["timestamp"], payload["status"],
                 payload["report_md"], payload["json_data"]),
            )
            conn.commit()
            conn.close()
    except Exception as e:
        print(f"[RunStore] 保存历史失败（不影响分析）: {e}")
    return run_id


def list_runs(limit: int = 50) -> list[dict]:
    """最近 N 条历史记录摘要（不含大字段 report_md/json_data）。"""
    try:
        with _LOCK:
            conn = _connect()
            rows = conn.execute(
                "SELECT run_id, stock_code, company_name, fiscal_year, "
                "timestamp, status FROM runs ORDER BY rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
            conn.close()
        return [
            {
                "run_id": r[0], "stock_code": r[1], "company_name": r[2],
                "fiscal_year": r[3], "timestamp": r[4], "status": r[5],
            }
            for r in rows
        ]
    except Exception as e:
        print(f"[RunStore] 查询历史失败: {e}")
        return []


def get_run(run_id: str) -> dict | None:
    """按 run_id 取回完整记录（含 report_md 与 json_data）。"""
    try:
        with _LOCK:
            conn = _connect()
            row = conn.execute(
                "SELECT run_id, stock_code, company_name, fiscal_year, "
                "timestamp, status, report_md, json_data FROM runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            conn.close()
        if row is None:
            return None
        return {
            "run_id": row[0], "stock_code": row[1], "company_name": row[2],
            "fiscal_year": row[3], "timestamp": row[4], "status": row[5],
            "report_md": row[6] or "",
            "json_data": json.loads(row[7]) if row[7] else None,
        }
    except Exception as e:
        print(f"[RunStore] 取回历史失败: {e}")
        return None


def delete_run(run_id: str) -> bool:
    """删除一条历史记录，返回是否删除成功。"""
    try:
        with _LOCK:
            conn = _connect()
            cur = conn.execute("DELETE FROM runs WHERE run_id=?", (run_id,))
            conn.commit()
            deleted = cur.rowcount > 0
            conn.close()
        return deleted
    except Exception as e:
        print(f"[RunStore] 删除历史失败: {e}")
        return False
