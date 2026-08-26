"""
PDF annual report downloader — download annual report PDFs from cninfo (巨潮资讯网).

Typical usage:
    path = download_annual_report("600519", year="2025")
    # Downloads to downloads/600519_2025_年报.pdf by default
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import akshare as ak
import requests

# Default download directory (relative to project root)
_DEFAULT_DOWNLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "downloads"

# User-agent for HTTP requests
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}

# Patterns to exclude from annual report search results
_EXCLUDE_PATTERNS = [
    "英文版", "摘要", "摘要版",
    "业绩预告", "业绩快报",
    "更正", "补充",
]


def search_annual_reports(
    stock_code: str,
    year: Optional[str] = None,
) -> list[dict]:
    """
    Search for annual report disclosures for a given stock.

    Args:
        stock_code: 6-digit A-share stock code (e.g., "600519").
        year: Fiscal year to search (default: current year, covers reports
              published in the following year). If None, uses the current year.

    Returns:
        List of report dicts with keys: stock_code, name, announcement_id,
        announcement_time, pdf_url.
    """
    if year is None:
        year = str(datetime.now().year)

    # Annual reports are typically published in Q1-Q2 of the following year.
    # Search from Jan 1 of year+1 through mid-year.
    fiscal_year = int(year)
    start_date = f"{fiscal_year + 1}0101"
    end_date = datetime.now().strftime("%Y%m%d")

    try:
        df = ak.stock_zh_a_disclosure_report_cninfo(
            symbol=stock_code,
            market="沪深京",
            keyword="",
            category="年报",
            start_date=start_date,
            end_date=end_date,
        )
    except Exception as e:
        # Fallback: try searching in the same year (some reports publish early)
        try:
            start_date = f"{fiscal_year}0101"
            df = ak.stock_zh_a_disclosure_report_cninfo(
                symbol=stock_code,
                market="沪深京",
                keyword="",
                category="年报",
                start_date=start_date,
                end_date=end_date,
            )
        except Exception as e2:
            raise RuntimeError(
                f"搜索年报失败: stock_code={stock_code}, year={year}\n"
                f"  原因: {e2}"
            )

    if df is None or df.empty:
        return []

    def _col(row, *names):
        """按列名取值（兼容不同 akshare 版本），找不到返回空串。"""
        for n in names:
            if n in row.index:
                v = row[n]
                if v is not None and str(v) != "nan":
                    return str(v)
        return ""

    results = []
    for _, row in df.iterrows():
        name = _col(row, "名称", "简称")
        # Skip English versions, summaries, corrections
        skip = False
        for pat in _EXCLUDE_PATTERNS:
            if pat in name:
                skip = True
                break
        if skip:
            continue

        # Extract announcement ID from the detail URL
        detail_url = _col(row, "链接")
        aid_match = re.search(r"announcementId=(\d+)", detail_url)
        if not aid_match:
            continue
        announcement_id = aid_match.group(1)

        # Extract announcement time
        announcement_time = _col(row, "时间")

        # Construct PDF URL（https，避免 http 明文/重定向问题）
        pdf_url = (
            f"https://static.cninfo.com.cn/finalpage/"
            f"{announcement_time}/{announcement_id}.PDF"
        )

        results.append({
            "stock_code": stock_code,
            "name": name,
            "announcement_id": announcement_id,
            "announcement_time": announcement_time,
            "pdf_url": pdf_url,
        })

    # 财年校验：优先选择名称中包含目标财年的报告（如 "2024年年度报告"），
    # 避免搜索窗口内夹带其他年份的补充披露
    if results:
        year_match = [r for r in results if str(fiscal_year) in r["name"]]
        if year_match:
            return year_match
    return results


def download_annual_report(
    stock_code: str,
    year: Optional[str] = None,
    output_dir: Optional[str] = None,
    overwrite: bool = False,
) -> str:
    """
    Download the annual report PDF for a given stock and year.

    Searches cninfo for the annual report, then downloads the PDF.

    Args:
        stock_code: 6-digit A-share stock code (e.g., "600519").
        year: Fiscal year (e.g., "2025"). If None, auto-detects the latest.
        output_dir: Directory to save the PDF. Defaults to downloads/.
        overwrite: If True, re-download even if the file already exists.

    Returns:
        Absolute path to the downloaded PDF file.

    Raises:
        RuntimeError: If no matching annual report is found or download fails.
    """
    if year is None:
        year = str(datetime.now().year - 1)  # Default to last year's report

    # 1. Search for annual report
    reports = search_annual_reports(stock_code, year)
    if not reports:
        raise RuntimeError(
            f"未找到 {stock_code} 的 {year} 年年报。\n"
            f"  请确认: (1) 股票代码正确 (2) 年报已发布 (3) 网络连接正常"
        )

    # Use the first (primary) report — should be the main Chinese annual report
    report = reports[0]
    pdf_url = report["pdf_url"]

    # 2. Determine output path
    out_dir = Path(output_dir) if output_dir else _DEFAULT_DOWNLOAD_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    filename = f"{stock_code}_{year}_年报.pdf"
    filepath = out_dir / filename

    # 3. Check cache
    if filepath.exists() and not overwrite:
        print(f"[PDF Download] 文件已存在: {filepath}")
        return str(filepath.resolve())

    # 4. Download
    print(f"[PDF Download] 正在下载 {stock_code} {year}年年报...")
    print(f"  URL: {pdf_url}")

    try:
        resp = requests.get(pdf_url, headers=_HEADERS, timeout=60, stream=True)
        resp.raise_for_status()

        total_size = int(resp.headers.get("content-length", 0))
        content_type = resp.headers.get("content-type", "")

        # 大小上限：年报 PDF 一般 < 50MB，超过 200MB 视为异常，避免拖垮磁盘/内存
        MAX_PDF_SIZE = 200 * 1024 * 1024
        if total_size > MAX_PDF_SIZE:
            raise RuntimeError(
                f"PDF 文件过大（{total_size / 1024 / 1024:.0f}MB > 200MB），已中止下载")

        if "pdf" not in content_type.lower() and total_size < 1000:
            # Small non-PDF response likely means the URL pattern changed
            body = resp.text[:200]
            raise RuntimeError(
                f"下载的不是 PDF 文件 (Content-Type: {content_type})。\n"
                f"  响应内容: {body}"
            )

        downloaded = 0
        with open(filepath, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total_size > 0:
                        pct = downloaded / total_size * 100
                        bar_len = 30
                        filled = int(bar_len * downloaded / total_size)
                        bar = "#" * filled + "-" * (bar_len - filled)
                        print(
                            f"\r  下载进度: [{bar}] {pct:.0f}% "
                            f"({downloaded / 1024:.0f}KB / {total_size / 1024:.0f}KB)",
                            end="",
                            flush=True,
                        )
        print()  # newline after progress bar

    except requests.RequestException as e:
        if filepath.exists():
            filepath.unlink()  # clean up partial download
        raise RuntimeError(f"PDF 下载失败: {e}")

    abs_path = str(filepath.resolve())
    size_kb = filepath.stat().st_size / 1024
    print(f"[PDF Download] 完成: {abs_path} ({size_kb:.0f} KB)")
    return abs_path


def download_and_parse(
    stock_code: str,
    year: Optional[str] = None,
    output_dir: Optional[str] = None,
    overwrite: bool = False,
) -> tuple[str, str]:
    """
    Download the annual report PDF and return both the file path and
    the extracted text content.

    Returns:
        (pdf_file_path, extracted_text)
    """
    pdf_path = download_annual_report(
        stock_code, year=year,
        output_dir=output_dir,
        overwrite=overwrite,
    )

    from src.utils.pdf_parser import parse_pdf
    text = parse_pdf(pdf_path)
    return pdf_path, text
