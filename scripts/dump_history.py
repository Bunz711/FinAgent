#!/usr/bin/env python
"""查看 data/analysis_history.db 的原始存储内容（结构 + 导出样例）。"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

_DB = Path(__file__).resolve().parent.parent / "data" / "analysis_history.db"


def show_schema() -> None:
    conn = sqlite3.connect(str(_DB))
    print("== 表结构 ==")
    for row in conn.execute("SELECT sql FROM sqlite_master WHERE type='table'"):
        print(row[0])
    print()
    print("== 各列大小（最近 5 条）==")
    rows = conn.execute(
        "SELECT run_id, stock_code, fiscal_year, timestamp, "
        "LENGTH(report_md), LENGTH(json_data) FROM runs ORDER BY rowid DESC LIMIT 5"
    ).fetchall()
    print(f"{'run_id':<9} {'代码':<8} {'财年':<5} {'时间':<20} {'report_md':>10} {'json_data':>10}")
    for r in rows:
        print(f"{r[0]:<9} {r[1]:<8} {r[2]:<5} {r[3]:<20} {r[4]:>10} {r[5]:>10}")
    conn.close()


def show_structure(run_id: str) -> None:
    """打印一条 json_data 的结构树（键 + 类型 + 长度摘要）。"""
    conn = sqlite3.connect(str(_DB))
    row = conn.execute("SELECT json_data FROM runs WHERE run_id=?", (run_id,)).fetchone()
    conn.close()
    if not row:
        print(f"未找到 run_id={run_id}")
        sys.exit(1)
    data = json.loads(row[0])

    def walk(obj, prefix: str, depth: int):
        if depth > 6:
            print(f"{prefix}...")
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, dict):
                    print(f"{prefix}{k}: dict({len(v)} keys)")
                    walk(v, prefix + "  ", depth + 1)
                elif isinstance(v, list):
                    print(f"{prefix}{k}: list[{len(v)}]")
                    if v and depth < 5:
                        walk(v[0], prefix + "  [0] ", depth + 1)
                else:
                    s = str(v)
                    print(f"{prefix}{k}: {type(v).__name__} = {s[:80]}{'...' if len(s) > 80 else ''}")

    print(f"\n== json_data 结构树（run_id={run_id}）==")
    walk(data, "", 0)


def export_raw(run_id: str) -> Path:
    """把一条完整 json_data 导出为 pretty JSON 文件。"""
    conn = sqlite3.connect(str(_DB))
    row = conn.execute(
        "SELECT json_data, report_md FROM runs WHERE run_id=?", (run_id,)).fetchone()
    conn.close()
    if not row:
        print(f"未找到 run_id={run_id}")
        sys.exit(1)
    out = Path(__file__).resolve().parent.parent / "data" / f"raw_{run_id}.json"
    out.write_text(json.dumps(json.loads(row[0]), ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"完整原始 JSON 已导出: {out} ({out.stat().st_size} bytes)")
    return out


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="查看分析历史原始数据")
    ap.add_argument("--schema", action="store_true", help="显示表结构与列大小")
    ap.add_argument("--tree", type=str, default=None, help="打印指定 run_id 的 json_data 结构树")
    ap.add_argument("--export", type=str, default=None, help="导出指定 run_id 的完整原始 JSON")
    args = ap.parse_args()

    if args.schema:
        show_schema()
    if args.tree:
        show_structure(args.tree)
    if args.export:
        export_raw(args.export)
    if not (args.schema or args.tree or args.export):
        show_schema()
        show_structure("__latest__")
