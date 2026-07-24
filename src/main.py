"""
CLI entry point for FinAgent v4.0 — five-dimension analysis.

Usage:
    python -m src.main --stock 600519                  # generate report
    python -m src.main --stock 600519 --excel report.xlsx  # + Excel export
    python -m src.main --stock 600519 --download-pdf    # download annual report PDF
    python -m src.main --stock 600519 --download-pdf --analyze-pdf
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=_ENV_PATH)


def main():
    parser = argparse.ArgumentParser(
        description="FinAgent v4.0 — A股财报五维度智能分析系统",
    )
    parser.add_argument("--stock", type=str, default=None,
                        help="股票代码（6位数字，如 600519）")
    parser.add_argument("--pdf", type=str, default=None,
                        help="PDF 年报文件路径")
    parser.add_argument("--output", type=str, default=None,
                        help="将 Markdown 报告输出到文件")
    parser.add_argument("--json", type=str, default=None,
                        help="将 WorkingMemory JSON 输出到文件")
    parser.add_argument("--year", type=str, default=None,
                        help="财报年份（不指定则自动检测最新）")
    parser.add_argument("--no-stream", action="store_true", default=False,
                        help="禁用 Token 流式输出")
    parser.add_argument("--excel", type=str, default=None,
                        help="导出 Excel 报告（5-sheet: 原始数据/五维分析/风险清单/事实核验/综合结论）")
    parser.add_argument("--download-pdf", action="store_true", default=False,
                        help="从巨潮资讯网下载年报 PDF（需配合 --stock 和 --year）")
    parser.add_argument("--download-dir", type=str, default=None,
                        help="PDF 下载目录（默认 downloads/）")
    parser.add_argument("--analyze-pdf", action="store_true", default=False,
                        help="下载年报 PDF 后自动进行分析")
    parser.add_argument("--ui", action="store_true", default=False,
                        help="启动 Web 界面（浏览器访问 localhost:8899）")

    args = parser.parse_args()

    # ---- Web UI mode ----
    if args.ui:
        print("启动 Web 界面... 浏览器访问 http://localhost:8899")
        import uvicorn
        from web.server import app
        uvicorn.run(app, host="0.0.0.0", port=8899, log_level="info")
        return

    # ---- PDF download only ----
    if args.download_pdf and not args.analyze_pdf:
        if not args.stock:
            parser.print_help()
            print("\n错误: --download-pdf 需要配合 --stock 参数使用")
            sys.exit(1)
        from src.utils.pdf_downloader import download_annual_report
        try:
            path = download_annual_report(
                stock_code=args.stock, year=args.year, output_dir=args.download_dir)
            print(f"\nPDF 已下载至: {path}")
        except RuntimeError as e:
            print(f"\n下载失败: {e}")
            sys.exit(1)
        return

    # ---- Validate input ----
    if not args.stock and not args.pdf:
        parser.print_help()
        print("\n错误: 必须提供 --stock 或 --pdf 参数")
        sys.exit(1)

    if args.stock:
        if not args.stock.isdigit() or len(args.stock) != 6:
            print(f"\n错误: 股票代码格式不正确 — '{args.stock}'，应为 6 位数字，如 600519")
            sys.exit(1)
        if args.stock[0] not in ('0', '3', '6'):
            print(f"\n错误: 股票代码 '{args.stock}' 不符合 A 股编码规则（需以 0/3/6 开头）")
            sys.exit(1)

    # ---- PDF download before analysis ----
    pdf_path = args.pdf
    if args.download_pdf and args.analyze_pdf and args.stock:
        from src.utils.pdf_downloader import download_annual_report
        try:
            pdf_path = download_annual_report(
                stock_code=args.stock, year=args.year,
                output_dir=args.download_dir)
            print()
        except RuntimeError as e:
            print(f"\nPDF 下载失败: {e}")
            sys.exit(1)

    # ---- Run analysis ----
    from src.graph import analyze_with_langgraph
    from src.models.analysis_context import AnalysisConfig

    config = AnalysisConfig(streaming_enabled=not args.no_stream)

    print(f"\n{'=' * 60}")
    print(f"  FinAgent v4.0 — A股财报五维度智能分析")
    print(f"{'=' * 60}\n")

    wm = analyze_with_langgraph(
        config=config,
        stock_code=args.stock,
        pdf_path=pdf_path,
        year=args.year,
    )

    if wm.errors:
        err_text = "; ".join(wm.errors)
        if "stock" in err_text.lower() or "code" in err_text.lower():
            print(f"\n错误: 股票代码 '{args.stock}' 可能不存在或暂无数据。")
            print(f"  原始错误: {err_text}")
        else:
            print(f"\n发生错误: {err_text}")
        sys.exit(1)

    # Generate report
    from src.output.report_generator import render_markdown_report
    report = render_markdown_report(wm)
    print(report)

    # Save Markdown
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"\n报告已保存至: {args.output}")

    # Save JSON
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(wm.to_dict(), f, ensure_ascii=False, indent=2)
        print(f"JSON 数据已保存至: {args.json}")

    # Export Excel
    if args.excel:
        from src.output.excel_exporter import generate_excel_report
        try:
            path = generate_excel_report(wm, args.excel)
            print(f"Excel 报告已保存至: {path}")
        except ImportError:
            print("错误: 需要安装 openpyxl 才能导出 Excel. pip install openpyxl")


if __name__ == "__main__":
    main()
