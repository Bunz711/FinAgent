"""
CLI entry point for the A股财报多Agent分析系统.

Usage:
    python -m src.main --stock 600519                  # 生成报告
    python -m src.main --stock 600519 -i               # 交互式问答
    python -m src.main --stock 600519 --download-pdf   # 下载年报PDF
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


def _build_help_text() -> str:
    return """\
可用命令:
  /report 或 /r    生成多Agent分析报告
  /quit 或 /exit   退出交互模式
  /help            显示此帮助

直接输入问题即可对当前股票的财务数据进行提问。"""


def _interactive_session(stock_code: str, year: str = None, pdf_path: str = None):
    """
    Interactive Q&A session for a single stock.

    Flow:
      1. Fetch financial data
      2. Enter chat loop (pre-report Q&A)
      3. /report → generate report → continue chat (post-report Q&A)
      4. /quit → exit
    """
    from src.data_fetcher.akshare_fetcher import fetch_all
    from src.output.report_generator import render_markdown_report

    # ── Step 1: Fetch data ──────────────────────────────────────────────
    print(f"\n正在获取 {stock_code} 的财务数据...")
    wm = fetch_all(stock_code, year=year)
    if wm.errors:
        print(f"数据获取出错: {wm.errors}")
        return
    company = wm.extracted_data.company_name
    fy = wm.extracted_data.fiscal_year
    print(f"数据获取完成: {company} ({stock_code}) {fy}年年报\n")

    # ── Step 2: Setup chat ──────────────────────────────────────────────
    from src.graph.agents import create_llm_a, run_chat_agent
    from src.graph.agents import set_streaming as set_agent_streaming

    set_agent_streaming(True)
    llm = create_llm_a()

    chat_history: list = []
    report_text: str | None = None
    report_generated = False

    print(f"进入交互问答模式（{company} {fy}年年报）")
    print(f"输入 /report 生成报告，输入 /quit 退出")
    print("-" * 50)

    while True:
        try:
            user_input = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n退出交互模式")
            break

        if not user_input:
            continue

        # ── Handle special commands ───────────────────────────────────
        if user_input in ("/quit", "/exit", "/q"):
            print("退出交互模式")
            break

        if user_input in ("/report", "/r"):
            if report_generated:
                print("报告已生成，输入新的问题或 /quit 退出")
                continue

            print("\n正在生成多Agent分析报告...\n")
            from src.graph import run_analysis_pipeline
            wm = run_analysis_pipeline(wm)
            if wm.errors:
                print(f"\n报告生成出错: {wm.errors}")
                continue
            report_text = render_markdown_report(wm)
            report_generated = True
            print(report_text)
            print("-" * 50)
            print("报告已生成，可以继续提问（如对报告内容有疑问）")
            continue

        if user_input == "/help":
            print(_build_help_text())
            continue

        # ── Q&A ────────────────────────────────────────────────────────
        print()  # spacing
        try:
            response = run_chat_agent(
                llm=llm,
                user_message=user_input,
                wm=wm,
                chat_history=chat_history,
                report_text=report_text,
            )
        except Exception as e:
            print(f"[错误] 问答失败: {e}")
            continue

        print(response)
        print("-" * 50)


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
    parser.add_argument(
        "--no-stream", action="store_true", default=False,
        help="禁用Token流式输出（默认开启流式）",
    )
    parser.add_argument(
        "--download-pdf", action="store_true", default=False,
        help="从巨潮资讯网下载年报PDF（需配合 --stock 和 --year 使用）",
    )
    parser.add_argument(
        "--download-dir", type=str, default=None,
        help="PDF下载目录（默认 downloads/）",
    )
    parser.add_argument(
        "--analyze-pdf", action="store_true", default=False,
        help="下载年报PDF后自动进行多Agent分析",
    )
    parser.add_argument(
        "-i", "--interactive", action="store_true", default=False,
        help="交互式问答模式（先获取数据，可自由提问，输入 /report 生成报告）",
    )
    parser.add_argument(
        "--ui", action="store_true", default=False,
        help="启动桌面 GUI（customtkinter 图形界面）",
    )

    args = parser.parse_args()

    # ---- Desktop GUI mode ----
    if args.ui:
        from src.ui import launch_ui
        launch_ui()
        return

    # ---- PDF download only (no analysis) ----
    if args.download_pdf and not args.analyze_pdf:
        if not args.stock:
            parser.print_help()
            print("\n错误：--download-pdf 需要配合 --stock 参数使用")
            sys.exit(1)
        from src.utils.pdf_downloader import download_annual_report
        try:
            pdf_path = download_annual_report(
                stock_code=args.stock,
                year=args.year,
                output_dir=args.download_dir,
            )
            print(f"\nPDF 已下载至: {pdf_path}")
        except RuntimeError as e:
            print(f"\n下载失败: {e}")
            sys.exit(1)
        return

    # ---- Interactive Q&A mode ----
    if args.interactive:
        if not args.stock:
            parser.print_help()
            print("\n错误：交互式模式需要配合 --stock 参数使用")
            sys.exit(1)
        _interactive_session(stock_code=args.stock, year=args.year)
        return

    # ---- Single stock analysis ----
    if not args.stock and not args.pdf:
        parser.print_help()
        print("\n错误：必须提供 --stock 或 --pdf 参数")
        sys.exit(1)

    # Configure streaming before importing graph modules
    if args.no_stream:
        from src.graph.agents import set_streaming
        set_streaming(False)

    # ---- Download PDF before analysis ----
    pdf_path = args.pdf
    if args.download_pdf and args.analyze_pdf and args.stock:
        from src.utils.pdf_downloader import download_annual_report
        try:
            pdf_path = download_annual_report(
                stock_code=args.stock,
                year=args.year,
                output_dir=args.download_dir,
            )
            print()  # blank line before analysis output
        except RuntimeError as e:
            print(f"\nPDF 下载失败: {e}")
            sys.exit(1)

    from src.graph import analyze_with_langgraph
    print(f"\n{'='*60}")
    print(f"  A股财报多Agent分析系统")
    print(f"{'='*60}\n")
    wm = analyze_with_langgraph(stock_code=args.stock, pdf_path=pdf_path, year=args.year)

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
