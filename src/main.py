"""
CLI entry point for FinAgent v4.0.1 — five-dimension analysis.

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
import time
from pathlib import Path

from src.application.analysis import AnalysisRequest, execute_analysis
from src.settings import accounts_enabled, load_environment

load_environment()


def _run_batch(requests: list[AnalysisRequest], args, history) -> None:
    """
    批量分析多只股票：逐只运行完整管线，打印摘要行；
    --output-dir 指定时每只保存一份 Markdown 报告。
    """
    from src.output.report_generator import render_markdown_report

    out_dir = None
    if args.output_dir:
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

    total_start = time.time()
    print(f"\n批量分析 {len(requests)} 只股票...\n")
    ok_count = 0
    for i, request in enumerate(requests, 1):
        code = request.stock_code
        print(f"[{i}/{len(requests)}] {code} 分析中...")
        try:
            wm = execute_analysis(request, streaming=not args.no_stream, history=history)
        except Exception as e:
            print(f"  !! {code} 分析异常: {e}")
            continue
        if wm.errors:
            print(f"  !! {code} 数据获取失败: {'; '.join(wm.errors)}")
            continue

        report = render_markdown_report(wm)
        syn = wm.dimension_results.get("_synthesis", {})
        verdict = syn.get("overall_sentiment", "?") if isinstance(syn, dict) else "?"
        acc = f"{wm.fact_check.accuracy_pct:.0%}" if wm.fact_check else "N/A"
        print(f"  ✓ {code} {wm.extracted_data.company_name} | 判断={verdict} | "
              f"核验准确率={acc} | {wm.elapsed_seconds:.1f}s")
        ok_count += 1

        if out_dir:
            fname = out_dir / f"{code}_{wm.extracted_data.fiscal_year}.md"
            fname.write_text(report, encoding="utf-8")
            print(f"    报告已保存: {fname}")

    print(f"\n批量分析完成：成功 {ok_count}/{len(requests)}，"
          f"总耗时 {time.time() - total_start:.1f}s")


def main():
    parser = argparse.ArgumentParser(
        description="FinAgent v4.0.1 — A股财报五维度智能分析系统",
    )
    parser.add_argument("--stock", type=str, default=None,
                        help="股票代码（6位数字，如 600519）")
    parser.add_argument("--stocks", type=str, default=None,
                        help="批量分析：逗号分隔的多只股票代码，如 600519,000858,300750")
    parser.add_argument("--output-dir", type=str, default=None,
                        help="批量分析时报告输出目录（可选，配合 --stocks）")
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
    parser.add_argument("--history", type=int, nargs="?", const=10, default=None,
                        help="列出最近 N 条分析历史（默认 10 条）")
    parser.add_argument("--history-get", type=str, default=None,
                        help="按 run_id 取回历史 Markdown 报告")
    parser.add_argument("--ui", action="store_true", default=False,
                        help="启动 Web 界面（浏览器访问 localhost:8899）")

    parser.add_argument("--username", help="账号模式用户名，密码通过终端输入")
    args = parser.parse_args()

    # ---- Web UI mode ----
    if args.ui:
        print("启动 Web 界面... 浏览器访问 http://localhost:8899")
        import uvicorn
        from web.server import app
        uvicorn.run(app, host="0.0.0.0", port=8899, log_level="info")
        return

    from src.application.history import configured_history
    owner = None
    if accounts_enabled():
        import os
        from getpass import getpass
        from src.storage.accounts import authenticate
        username = args.username or os.getenv("FINAGENT_USERNAME")
        if not username:
            parser.error("请指定 --username")
        user = authenticate(username, getpass("密码: "))
        if user is None:
            parser.error("用户名或密码错误")
        owner = user.id
    history = configured_history(owner)

    # ---- History mode ----
    if args.history is not None or args.history_get:
        if args.history_get:
            rec = history.get_run(args.history_get)
            if not rec:
                print(f"未找到 run_id={args.history_get} 的历史记录")
                sys.exit(1)
            print(rec["report_md"] or "(该记录没有 Markdown 报告)")
            return
        runs = history.list_runs(limit=args.history or 10)
        if not runs:
            print("暂无分析历史（运行过 python -m src.main --stock xxx 后会自动记录）")
            return
        print(f"{'run_id':<10} {'代码':<8} {'公司':<18} {'财年':<6} {'时间':<20} 状态")
        for r in runs:
            print(f"{r['run_id']:<10} {r['stock_code']:<8} {r['company_name']:<18} "
                  f"{r['fiscal_year']:<6} {r['timestamp']:<20} {r['status']}")
        return

    # ---- Batch analysis mode ----
    if args.stocks:
        codes = [c.strip() for c in args.stocks.split(",") if c.strip()]
        if not codes:
            print("错误: --stocks 需为逗号分隔的 6 位数字股票代码，如 600519,000858")
            sys.exit(1)
        try:
            requests = [AnalysisRequest(stock_code=code, year=args.year) for code in codes]
        except ValueError as exc:
            parser.error(str(exc))
        _run_batch(requests, args, history)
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

    try:
        AnalysisRequest(stock_code=args.stock, pdf_path=args.pdf).validate_single_stock()
    except ValueError as exc:
        parser.error(str(exc))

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
    print(f"\n{'=' * 60}")
    print(f"  FinAgent v4.0.1 — A股财报五维度智能分析")
    print(f"{'=' * 60}\n")

    wm = execute_analysis(
        AnalysisRequest(stock_code=args.stock, pdf_path=pdf_path, year=args.year),
        streaming=not args.no_stream, history=history,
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
