#!/usr/bin/env python
"""
分析历史质量摘要 — 从 data/analysis_history.db 提取每次分析的
耗时/token/完整度/核验准确率/维度结论，便于压测结果复盘。

用法:
    python scripts/analyze_history.py [--limit 20] [--detail <run_id>]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "analysis_history.db"

DIM_LABELS = {
    "growth": "成长性", "profitability": "盈利能力",
    "financial_health": "财务健康", "operational_efficiency": "运营效率",
    "valuation": "估值",
}


def _rows(limit: int):
    conn = sqlite3.connect(str(_DB_PATH))
    rows = conn.execute(
        "SELECT run_id, timestamp, json_data FROM runs ORDER BY timestamp DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return rows


def summarize(limit: int = 20) -> None:
    rows = _rows(limit)
    if not rows:
        print("暂无历史记录")
        return
    print(f"{'run_id':<9} {'时间':<9} {'耗时(s)':<9} {'token':<7} "
          f"{'完整度':<7} {'核验':<6} 综合判断")
    for run_id, ts, jd in rows:
        wm = json.loads(jd)
        md = wm.get("metadata", {})
        fc = wm.get("fact_check") or {}
        syn = (wm.get("dimension_results") or {}).get("_synthesis") or {}
        print(f"{run_id:<9} {ts[5:16]:<9} {md.get('elapsed_seconds', 0):<9.1f} "
              f"{md.get('total_tokens', 0):<7} "
              f"{md.get('data_completeness', 0) * 100:<6.0f}% "
              f"{md.get('fact_check_accuracy', 0) * 100:<5.0f}% "
              f"{syn.get('overall_sentiment', '?')} ({syn.get('overall_confidence', 0) * 100:.0f}%)")
    print(f"\n共 {len(rows)} 条 | 用 --detail <run_id> 查看单次维度明细")


def detail(run_id: str) -> None:
    rows = _rows(1000)
    hit = next((r for r in rows if r[0] == run_id), None)
    if hit is None:
        print(f"未找到 run_id={run_id}")
        sys.exit(1)
    _, ts, jd = hit
    wm = json.loads(jd)
    md = wm.get("metadata", {})
    fc = wm.get("fact_check") or {}
    dq = wm.get("data_quality") or {}
    dims = wm.get("dimension_results") or {}
    syn = dims.get("_synthesis") or {}

    print(f"run_id: {run_id} | {ts}")
    print(f"公司: {wm.get('extracted_data', {}).get('company_name')} "
          f"({wm.get('extracted_data', {}).get('stock_code')}) "
          f"{wm.get('extracted_data', {}).get('fiscal_year')}年")
    print(f"耗时 {md.get('elapsed_seconds', 0):.1f}s | token {md.get('total_tokens', 0)} | "
          f"完整度 {md.get('data_completeness', 0) * 100:.0f}% "
          f"({dq.get('core_fields_fetched')}/{dq.get('core_fields_total')}) | "
          f"核验 {fc.get('verified_count')}/{fc.get('total_claims')} "
          f"({md.get('fact_check_accuracy', 0) * 100:.0f}%)")
    print("--- 五维度 ---")
    for d, label in DIM_LABELS.items():
        da = dims.get(d)
        if not da:
            print(f"  {label}: 数据不足")
            continue
        print(f"  {label}: {da.get('sentiment', '?')} (置信度 {da.get('confidence', 0) * 100:.0f}%)")
        for f in (da.get("key_findings") or [])[:2]:
            print(f"    - {f}")
    print("--- 综合结论 ---")
    print(f"  整体判断: {syn.get('overall_sentiment', '?')} "
          f"(置信度 {syn.get('overall_confidence', 0) * 100:.0f}%)")
    print(f"  一句话: {syn.get('one_line_summary', 'N/A')}")
    print(f"  核心洞察: {str(syn.get('core_insight', ''))[:100]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="分析历史质量摘要")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--detail", type=str, default=None,
                        help="查看单次 run_id 的维度明细")
    args = parser.parse_args()
    if args.detail:
        detail(args.detail)
    else:
        summarize(args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
