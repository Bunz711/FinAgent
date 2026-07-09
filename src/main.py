"""
CLI entry point for the A股财报多Agent分析系统.

Usage:
    python -m src.main --stock 600519
    python -m src.main --pdf report.pdf
"""
from __future__ import annotations

import argparse
import json
import sys

from pathlib import Path

from dotenv import load_dotenv

# Load .env from project root (not CWD), before importing modules that read env vars
_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=_ENV_PATH)


def main():
    parser = argparse.ArgumentParser(
        description="A股财报多Agent分析系统 v3.0 — 基于异质大模型的多空辩论框架",
    )
    parser.add_argument(
        "--stock", type=str, default=None,
        help="股票代码（6位数字，如 600519）",
    )
    parser.add_argument(
        "--pdf", type=str, default=None,
        help="PDF年报文件路径",
    )
    parser.add_argument(
        "--output", type=str, default=None,
        help="将Markdown报告输出到文件",
    )
    parser.add_argument(
        "--json", type=str, default=None,
        help="将原始WorkingMemory JSON输出到文件",
    )
    parser.add_argument(
        "--year", type=str, default=None,
        help="财报年份（不指定则自动检测最新年报）",
    )

    args = parser.parse_args()

    # ---- Single stock analysis ----
    if not args.stock and not args.pdf:
        parser.print_help()
        print("\n错误：必须提供 --stock 或 --pdf 参数")
        sys.exit(1)

    from src.graph import analyze_with_langgraph
    print(f"\n{'='*60}")
    print(f"  A股财报多Agent分析系统")
    print(f"{'='*60}\n")
    wm = analyze_with_langgraph(stock_code=args.stock, pdf_path=args.pdf, year=args.year)

    if wm.errors:
        print(f"\n发生错误: {wm.errors}")
        sys.exit(1)

    # Generate and display report
    from src.output.report_generator import render_markdown_report
    report = render_markdown_report(wm)

    print(report)

    # Save to file if requested
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"\n报告已保存至: {args.output}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(wm.to_dict(), f, ensure_ascii=False, indent=2)
        print(f"JSON数据已保存至: {args.json}")


if __name__ == "__main__":
    main()
