"""
akshare data fetcher — 获取A股财报数据（新浪财经来源）

Fetches: 三大报表 + 财务指标 + 行业分类 + 行业均值
纯代码实现，不经过 LLM。
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from threading import Semaphore
from typing import Any, Callable, Optional

# Rate limiting: max 3 concurrent akshare requests, 0.5s between each
_FETCH_SEMAPHORE = Semaphore(3)
_FETCH_STAGGER = 0.5

import akshare as ak

# Monkey-patch: akshare 1.18.64 cannot scrape company_type from East Money HTML
# because the page structure changed (soup.find(id="hidctype") returns None).
# For A-share stocks the correct companyType value is "4".
import akshare.stock_feature.stock_three_report_em as _three_report
_three_report._stock_balance_sheet_by_report_ctype_em = lambda symbol="SH600519": "4"

from src.models.working_memory import (
    CoreFinancials,
    ExtractedData,
    FinancialStatement,
    KeyRatios,
    ReportMeta,
    WorkingMemory,
)


def _detect_latest_year(stock_code: str) -> str:
    """Auto-detect the latest available annual report year."""
    try:
        df = ak.stock_financial_abstract_ths(symbol=stock_code, indicator="按报告期")
        if df is not None and not df.empty:
            date_col = _find_date_column(df, "stock_financial_abstract_ths")
            if date_col:
                annual = df[df[date_col].str.contains("-12-31", na=False)]
                if not annual.empty:
                    return str(annual[date_col].iloc[-1])[:4]
    except Exception:
        pass
    return str(datetime.now().year - 1)  # fallback: last year


def fetch_all(stock_code: str, year: Optional[str] = None) -> WorkingMemory:
    """
    Main entry: fetch all financial data for a stock, populate WorkingMemory.

    Args:
        stock_code: 6-digit A-share stock code (e.g., "600519")
        year: Fiscal year to fetch (auto-detect latest if None)

    Returns:
        WorkingMemory with extracted_data populated
    """
    if year is None:
        year = _detect_latest_year(stock_code)
        print(f"[DataFetcher] 自动检测到最新年报年份: {year}")
    wm = WorkingMemory()
    wm.report_meta = ReportMeta(
        stock_code=stock_code,
        fiscal_year=year,
        data_source="akshare",
    )

    try:
        # 1. Get company name (must run first)
        company_name = _get_company_name(stock_code)
        wm.report_meta.company_name = company_name

        # 2. Parallel fetch: core, statements, ratios, historical, industry
        # All independent of each other — run concurrently
        ed = ExtractedData(
            company_name=company_name, stock_code=stock_code, fiscal_year=year,
        )

        def _rate_limited(fn, *args):
            """Wrap a fetch function with semaphore + stagger + retry."""
            with _FETCH_SEMAPHORE:
                time.sleep(_FETCH_STAGGER)
                last_err = None
                for attempt in range(3):
                    try:
                        return fn(*args)
                    except Exception as e:
                        last_err = e
                        if attempt < 2:
                            time.sleep(2 ** attempt)  # 1s, 2s backoff
                raise last_err  # all retries exhausted

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures: dict[str, Any] = {
                "core": pool.submit(_rate_limited, _fetch_core_fields, stock_code, year),
                "income": pool.submit(_rate_limited, _fetch_income_statement, stock_code, year),
                "balance": pool.submit(_rate_limited, _fetch_balance_sheet, stock_code, year),
                "cashflow": pool.submit(_rate_limited, _fetch_cash_flow, stock_code, year),
                "ratios": pool.submit(_rate_limited, _fetch_key_ratios, stock_code, year),
                "historical": pool.submit(_rate_limited, _fetch_historical, stock_code),
                "industry": pool.submit(_rate_limited, _fetch_industry, stock_code),
            }

            # Collect results as they complete
            for name, fut in futures.items():
                try:
                    result = fut.result(timeout=30)
                except Exception as e:
                    print(f"  [DataFetcher] {name} fetch failed: {e}")
                    result = None

                if name == "core" and result is not None:
                    ed.core = result
                elif name == "income" and result is not None:
                    ed.income_statement = result
                elif name == "balance" and result is not None:
                    ed.balance_sheet = result
                elif name == "cashflow" and result is not None:
                    ed.cash_flow = result
                elif name == "ratios" and result is not None:
                    ed.key_ratios = result
                elif name == "historical" and result is not None:
                    (ed.history_revenue, ed.history_net_profit, ed.history_roe,
                     ed.history_gross_margin, ed.history_net_margin,
                     ed.history_debt_ratio) = result
                elif name == "industry" and result is not None:
                    ed.industry_name, static_benchmarks, ed.industry_peer_count = result

        # Back-fill core from cash flow statement
        core = ed.core
        if ed.cash_flow is not None and ed.cash_flow.operating_cash_flow is not None:
            core.operating_cash_flow = ed.cash_flow.operating_cash_flow

        # 3. Peers + benchmarks (depends on industry_name from step 2)
        # Default static_benchmarks (may be overwritten by industry fetch above)
        if "static_benchmarks" not in dir():
            static_benchmarks = {"gross_margin": None, "net_margin": None, "roe": None,
                                 "debt_ratio": None, "revenue_yoy": None}
        if ed.industry_name:
            ed.peers = _fetch_peers(stock_code, ed.industry_name, year)

        from src.tools.calculator import compute_industry_median_from_peers, update_benchmark_config
        from src.tools.calculator import load_benchmark_cache_info

        iname = ed.industry_name
        if iname and iname != "未分类":
            dynamic_benchmarks = compute_industry_median_from_peers(ed.peers)
            cache_info = load_benchmark_cache_info()
            if iname in cache_info and cache_info[iname].get("_metric_count", 0) > 0:
                print(f"  [Memory] 行业知识缓存命中: '{iname}'")
            elif dynamic_benchmarks:
                print(f"  [Memory] 新行业发现: '{iname}'")
            else:
                print(f"  [Memory] 行业 '{iname}' 暂无同行数据")
        else:
            dynamic_benchmarks = {}
            if not iname:
                print(f"  [Memory] 行业未识别，跳过知识缓存")

        ed.industry_avg_gross_margin = dynamic_benchmarks.get("gross_margin") or static_benchmarks.get("gross_margin")
        ed.industry_avg_net_margin = dynamic_benchmarks.get("net_margin") or static_benchmarks.get("net_margin")
        ed.industry_avg_roe = dynamic_benchmarks.get("roe") or static_benchmarks.get("roe")
        ed.industry_avg_debt_ratio = static_benchmarks.get("debt_ratio")
        ed.industry_avg_revenue_yoy = static_benchmarks.get("revenue_yoy")

        if dynamic_benchmarks:
            try:
                update_benchmark_config(iname, dynamic_benchmarks)
                print(f"  [Memory] 行业 '{iname}' 基准值已保存到知识库")
            except Exception:
                pass  # Non-critical, don't block the pipeline

        wm.extracted_data = ed
        wm.stage = "FETCH_DONE"

    except Exception as e:
        wm.errors.append(f"Data fetch error: {e}")
        wm.stage = "FETCH_ERROR"

    return wm


# In-memory cache for stock_info_a_code_name() result (all A-share stock names)
_stock_name_cache: dict[str, str] = {}


def _get_company_name(stock_code: str) -> str:
    """Get company name from stock code. Tries EM first, then THS-based full list as fallback."""
    # Source 1: East Money individual info (fast, single stock)
    for attempt in range(3):
        try:
            df = ak.stock_individual_info_em(symbol=stock_code, timeout=10)
            name_row = df[df["item"] == "股票简称"]
            if not name_row.empty:
                raw = str(name_row["value"].values[0])
                # Some akshare sources return names with spaces (e.g. "五 粮 液")
                return raw.replace(" ", "")
            break  # Got response but no name row — try fallback
        except Exception:
            if attempt < 2:
                time.sleep(1)

    # Source 2: Full A-share stock name list (THS source, works when EM is blocked)
    global _stock_name_cache
    if not _stock_name_cache:
        try:
            df = ak.stock_info_a_code_name()
            for _, row in df.iterrows():
                _stock_name_cache[str(row["code"])] = str(row["name"]).replace(" ", "")
        except Exception:
            pass

    if stock_code in _stock_name_cache:
        return _stock_name_cache[stock_code]

    return f"股票{stock_code}"


def _to_em_symbol(stock_code: str) -> str:
    """Convert 6-digit stock code to East Money format with SH/SZ prefix."""
    if stock_code.startswith("SH") or stock_code.startswith("SZ"):
        return stock_code
    if stock_code.startswith(("6", "5", "9")):
        return "SH" + stock_code
    return "SZ" + stock_code


def _find_date_column(df: Any, func_name: str = "") -> str:
    """Find the date/report-period column in a DataFrame.

    Tries common column names across akshare versions. Returns the matched
    column name, or empty string if none found (with a diagnostic print).
    """
    if not hasattr(df, 'columns'):
        return ""
    cols = list(df.columns)
    # Chinese names (old akshare) + English name (akshare 1.18.x _em APIs)
    candidates = ["报告日期", "报告期", "日期", "REPORT_DATE", "报告日"]
    for c in candidates:
        if c in cols:
            return c
    # Diagnostic: show available columns so the user can report the change
    print(f"[DataFetcher] {func_name}: no date column found. Available columns: {cols[:15]}")
    return ""


def _get_col(row: Any, *names: str, is_pct: bool = False) -> Optional[float]:
    """Try multiple column names (Chinese then English), return first match.

    Args:
        is_pct: If True, the value is expected in percentage points (0-100)
                and will be divided by 100 to get decimal form.
    """
    for n in names:
        v = row.get(n)
        if v is not None:
            val = _safe_float(v)
            if val is not None and is_pct:
                # Column name has (%) suffix or value is in percentage points
                if abs(val) > 1:
                    val = val / 100.0
            return val
    return None


def _safe_float(value: Any) -> Optional[float]:
    """Convert value to float safely, handling Chinese units (亿/万/%)."""
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            if v != v:
                return None
            return v
        s = str(value).strip()
        if not s or s == "nan":
            return None
        # Handle unit suffixes used by akshare 1.18.x 同花顺 API
        if s.endswith("亿"):
            v = float(s[:-1]) * 1e8
        elif s.endswith("万"):
            v = float(s[:-1]) * 1e4
        elif s.endswith("%"):
            v = float(s[:-1]) / 100.0
        else:
            v = float(s)
        if v != v:
            return None
        return v
    except (ValueError, TypeError):
        return None


def _fetch_core_fields(stock_code: str, year: str) -> CoreFinancials:
    """Fetch the 12 core fields from akshare."""
    core = CoreFinancials()

    try:
        # Use akshare's financial indicator interface
        # stock_financial_abstract_ths: 同花顺财务摘要
        # Retry up to 3 times for transient network errors (IncompleteRead etc.)
        df = None
        for attempt in range(3):
            try:
                df = ak.stock_financial_abstract_ths(symbol=stock_code, indicator="按报告期")
                break
            except Exception:
                if attempt < 2:
                    time.sleep(1)
        if df is None:
            return core
        if df is None or df.empty:
            return core

        date_col = _find_date_column(df, "stock_financial_abstract_ths")
        if not date_col:
            return core

        # Find the row for the target year's annual report
        # Date format in the dataframe is typically like "2024-12-31"
        target_date = f"{year}-12-31"
        row = df[df[date_col] == target_date]
        if row.empty:
            # Try to find closest date
            year_rows = df[df[date_col].str.startswith(year)]
            if not year_rows.empty:
                row = year_rows.iloc[[-1]]  # last entry for the year

        if row.empty:
            return core

        r = row.iloc[0]

        # Map fields - try old + new akshare column names
        # _safe_float handles unit suffixes (亿/万/%)
        core.revenue = _get_col(r, "营业总收入")
        core.net_profit = _get_col(r, "归属母公司净利润", "净利润")
        core.roe = _get_col(r, "净资产收益率")
        core.eps = _get_col(r, "每股收益", "基本每股收益")
        core.gross_margin = _get_col(r, "销售毛利率")
        core.net_margin = _get_col(r, "销售净利率")
        core.debt_ratio = _get_col(r, "资产负债率")

        # Normalize to 亿元: values already converted from 亿 suffix by _safe_float
        if core.revenue is not None:
            core.revenue = core.revenue / 1e8
        if core.net_profit is not None:
            core.net_profit = core.net_profit / 1e8

        # Handle percentage fields (some are 0-100, some 0-1)
        if core.roe and core.roe > 1:
            core.roe = core.roe / 100.0

    except Exception as e:
        print(f"[DataFetcher] Core fields fetch warning: {e}")

    # Supplement with stock_financial_analysis_indicator
    try:
        df2 = ak.stock_financial_analysis_indicator(symbol=stock_code, start_year=year)
        if df2 is not None and not df2.empty:
            latest = df2.iloc[-1] if not df2.empty else None
            if latest is not None:
                if core.gross_margin is None:
                    core.gross_margin = _get_col(latest, "销售毛利率", "销售毛利率(%)", is_pct=True)
                if core.net_margin is None:
                    core.net_margin = _get_col(latest, "销售净利率", "销售净利率(%)", is_pct=True)
                if core.debt_ratio is None:
                    core.debt_ratio = _get_col(latest, "资产负债率", "资产负债率(%)", is_pct=True)
                if core.current_ratio is None:
                    core.current_ratio = _get_col(latest, "流动比率")
                # Note: 每股经营现金流 is per-share, not total.
                # Total OCF is fetched from cash_flow statement separately.
                # roa is not part of CoreFinancials — it's in KeyRatios.
    except Exception:
        pass

    return core


def _fetch_statement(
    stock_code: str,
    year: str,
    source_fn,
    source_name: str,
    field_map: list[tuple[str, tuple[str, ...]]],
    post_build: Optional[Callable] = None,
) -> Optional[FinancialStatement]:
    """
    Generic financial statement fetcher.

    Flow: call akshare → find date column → filter by year → pick annual row
    → map columns via field_map.  Optional post_build callback for derived
    fields (e.g. free cash flow).
    """
    try:
        em_code = _to_em_symbol(stock_code)
        df = source_fn(symbol=em_code)
        if df is None or df.empty:
            return None

        date_col = _find_date_column(df, source_name)
        if not date_col:
            return None

        year_rows = df[df[date_col].str.startswith(year, na=False)]
        if year_rows.empty:
            return None

        annual = year_rows[year_rows[date_col].str.contains("-12-31", na=False)]
        if annual.empty:
            annual = year_rows.iloc[[-1]]

        r = annual.iloc[-1]

        def _f(*names: str) -> Optional[float]:
            v = _get_col(r, *names)
            return v / 1e8 if v is not None else None  # 元 → 亿元

        kwargs = {"year": year}
        for attr_name, col_names in field_map:
            kwargs[attr_name] = _f(*col_names)

        stmt = FinancialStatement(**kwargs)
        if post_build:
            post_build(stmt, _f)
        return stmt
    except Exception as e:
        print(f"[DataFetcher] {source_name} warning: {e}")
        return None


# ── Income statement field_map ──
_INCOME_FIELD_MAP: list[tuple[str, tuple[str, ...]]] = [
    ("revenue",             ("营业总收入", "TOTAL_OPERATE_INCOME")),
    ("operating_cost",      ("营业总成本", "TOTAL_OPERATE_COST")),
    ("selling_expense",     ("销售费用", "SALE_EXPENSE")),
    ("admin_expense",       ("管理费用", "MANAGE_EXPENSE")),
    ("rd_expense",          ("研发费用", "RESEARCH_EXPENSE")),
    ("operating_profit",    ("营业利润", "OPERATE_PROFIT")),
    ("net_profit",          ("净利润", "NETPROFIT")),
    ("net_profit_parent",   ("归属于母公司股东的净利润", "PARENT_NETPROFIT")),
]

# ── Balance sheet field_map ──
_BALANCE_FIELD_MAP: list[tuple[str, tuple[str, ...]]] = [
    ("total_assets",        ("资产总计", "TOTAL_ASSETS")),
    ("total_liabilities",   ("负债合计", "TOTAL_LIABILITIES")),
    ("equity_parent",       ("归属于母公司股东权益合计", "TOTAL_PARENT_EQUITY")),
    ("cash_equivalents",    ("货币资金", "MONETARYFUNDS")),
    ("inventory",           ("存货", "INVENTORY")),
    ("accounts_receivable", ("应收账款", "ACCOUNTS_RECE")),
]

# ── Cash flow field_map ──
_CASH_FLOW_FIELD_MAP: list[tuple[str, tuple[str, ...]]] = [
    ("operating_cash_flow", ("经营活动产生的现金流量净额", "NETCASH_OPERATE")),
    ("investing_cash_flow", ("投资活动产生的现金流量净额", "NETCASH_INVEST")),
    ("financing_cash_flow", ("筹资活动产生的现金流量净额", "NETCASH_FINANCE")),
    ("capex",               ("购建固定资产、无形资产和其他长期资产支付的现金", "CONSTRUCT_LONG_ASSET")),
]


def _cash_flow_post_build(stmt: FinancialStatement, _f: Callable):
    """Compute free cash flow = operating CF - |capex|."""
    ocf = stmt.operating_cash_flow
    capex = stmt.capex
    if ocf is not None and capex is not None:
        stmt.free_cash_flow = ocf - abs(capex)


def _fetch_income_statement(stock_code: str, year: str) -> Optional[FinancialStatement]:
    """Fetch income statement for the given year."""
    return _fetch_statement(
        stock_code, year,
        source_fn=ak.stock_profit_sheet_by_report_em,
        source_name="stock_profit_sheet_by_report_em",
        field_map=_INCOME_FIELD_MAP,
    )


def _fetch_balance_sheet(stock_code: str, year: str) -> Optional[FinancialStatement]:
    """Fetch balance sheet for the given year."""
    return _fetch_statement(
        stock_code, year,
        source_fn=ak.stock_balance_sheet_by_report_em,
        source_name="stock_balance_sheet_by_report_em",
        field_map=_BALANCE_FIELD_MAP,
    )


def _fetch_cash_flow(stock_code: str, year: str) -> Optional[FinancialStatement]:
    """Fetch cash flow statement for the given year."""
    return _fetch_statement(
        stock_code, year,
        source_fn=ak.stock_cash_flow_sheet_by_report_em,
        source_name="stock_cash_flow_sheet_by_report_em",
        field_map=_CASH_FLOW_FIELD_MAP,
        post_build=_cash_flow_post_build,
    )


def _fetch_key_ratios(stock_code: str, year: str) -> Optional[KeyRatios]:
    """Fetch key financial ratios."""
    try:
        df = ak.stock_financial_analysis_indicator(symbol=stock_code, start_year=year)
        if df is None or df.empty:
            return None

        latest = df.iloc[-1]

        return KeyRatios(
            year=year,
            gross_margin=_get_col(latest, "销售毛利率", "销售毛利率(%)", is_pct=True),
            net_margin=_get_col(latest, "销售净利率", "销售净利率(%)", is_pct=True),
            roe=_get_col(latest, "净资产收益率", "净资产收益率(%)", is_pct=True),
            roa=_get_col(latest, "总资产报酬率", "资产报酬率(%)", "净资产报酬率(%)", is_pct=True),
            debt_ratio=_get_col(latest, "资产负债率", "资产负债率(%)", is_pct=True),
            current_ratio=_get_col(latest, "流动比率"),
            quick_ratio=_get_col(latest, "速动比率"),
            eps=_get_col(latest, "每股收益", "基本每股收益", "摊薄每股收益(元)"),
            asset_turnover=_get_col(latest, "总资产周转率", "总资产周转率(次)"),
            inventory_turnover=_get_col(latest, "存货周转率", "存货周转率(次)"),
            revenue_yoy=_get_col(latest, "营业收入增长率", "主营业务收入增长率(%)", is_pct=True),
            net_profit_yoy=_get_col(latest, "净利润增长率", "净利润增长率(%)", is_pct=True),
        )
    except Exception as e:
        print(f"[DataFetcher] Key ratios warning: {e}")
        return None


def _fetch_historical(stock_code: str) -> tuple:
    """Fetch 4 years of historical data from stock_financial_abstract_ths.

    Returns (revenue, net_profit, roe, gross_margin, net_margin, debt_ratio).
    """
    try:
        df = None
        for attempt in range(3):
            try:
                df = ak.stock_financial_abstract_ths(symbol=stock_code, indicator="按报告期")
                break
            except Exception:
                if attempt < 2:
                    time.sleep(1)
        if df is None or df.empty:
            return [], [], [], [], [], []

        date_col = _find_date_column(df, "stock_financial_abstract_ths")
        if not date_col:
            return [], [], [], [], [], []

        h_rev, h_np, h_roe, h_gm, h_nm, h_dr = [], [], [], [], [], []

        annual_reports = df[df[date_col].str.contains("-12-31", na=False)]
        recent = annual_reports.tail(4)

        for _, r in recent.iterrows():
            yr = str(r[date_col])[:4]
            rev = _get_col(r, "营业总收入")
            np_ = _get_col(r, "归属母公司净利润", "净利润")
            roe_val = _get_col(r, "净资产收益率")
            gm = _get_col(r, "销售毛利率")
            nm = _get_col(r, "销售净利率")
            dr = _get_col(r, "资产负债率")

            if rev is not None:
                h_rev.append({"year": yr, "value": rev / 1e8})
            if np_ is not None:
                h_np.append({"year": yr, "value": np_ / 1e8})
            if roe_val is not None:
                h_roe.append({"year": yr, "value": roe_val})
            if gm is not None:
                h_gm.append({"year": yr, "value": gm})
            if nm is not None:
                h_nm.append({"year": yr, "value": nm})
            if dr is not None:
                h_dr.append({"year": yr, "value": dr})

        return h_rev, h_np, h_roe, h_gm, h_nm, h_dr

    except Exception as e:
        print(f"[DataFetcher] Historical data warning: {e}")
        return [], [], [], [], [], []


def _fetch_industry(stock_code: str) -> tuple[str, dict, int]:
    """Get industry classification and benchmarks."""
    try:
        # Source 1: East Money API
        df_info = None
        for attempt in range(3):
            try:
                df_info = ak.stock_individual_info_em(symbol=stock_code, timeout=10)
                break
            except Exception:
                if attempt < 2:
                    time.sleep(1)
        industry_name = "未分类"
        if df_info is not None:
            if isinstance(df_info, dict):
                industry_name = df_info.get("industry", "未分类")
            elif hasattr(df_info, 'iterrows'):
                for _, row in df_info.iterrows():
                    if row.get("item") == "行业":
                        industry_name = str(row.get("value", "未分类"))
                        break

        # Source 2: cninfo (巨潮资讯) profile — works when EM API is unavailable
        if industry_name == "未分类":
            try:
                df_profile = ak.stock_profile_cninfo(symbol=stock_code)
                cninfo_industry = df_profile["所属行业"].iloc[0] if not df_profile.empty else ""
                if cninfo_industry and cninfo_industry != "None":
                    industry_name = str(cninfo_industry)
                    print(f"  [DataFetcher] 行业分类来自cninfo: '{industry_name}'")
            except Exception:
                pass

        # Get industry PE/PB benchmarks
        benchmarks = {}
        peer_count = 0
        try:
            # Try to get industry financial data from akshare
            df_ind = ak.stock_board_industry_info_em(symbol=industry_name)
            if df_ind is not None and not df_ind.empty:
                peer_count = len(df_ind) if hasattr(df_ind, '__len__') else 0
        except Exception:
            pass

        return industry_name, benchmarks, peer_count

    except Exception as e:
        print(f"[DataFetcher] Industry warning: {e}")
        return "未分类", {}, 0


def _fetch_peers(stock_code: str, industry_name: str, year: str) -> list[dict]:
    """Fetch peer companies in the same industry with key financials."""
    peers = []
    try:
        # Use akshare's industry constituent interface.
        # Try new API name first, fall back to old name for compatibility.
        # Each attempt includes internal retries for transient network errors.
        df = None
        for attempt in range(3):
            try:
                df = ak.stock_board_industry_cons_em(symbol=industry_name)
                break
            except AttributeError:
                try:
                    df = ak.stock_board_industry_consem(symbol=industry_name)
                    break
                except AttributeError:
                    break  # Function doesn't exist in this akshare version
            except Exception:
                if attempt < 2:
                    time.sleep(1)
        if df is None or df.empty:
            return peers

        # Get top peers by market cap (limit to 5 for brevity)
        for i, (_, row) in enumerate(df.iterrows()):
            if i >= 5:
                break
            peer_code = str(row.get("代码", ""))
            peer_name = str(row.get("名称", ""))
            if peer_code == stock_code:
                continue
            peers.append({
                "code": peer_code,
                "name": peer_name,
                "revenue": None,
                "net_profit": None,
                "roe": None,
                "gross_margin": None,
            })

        # Try to fetch peer financials (may be slow, so limit)
        for peer in peers[:4]:
            try:
                core = _fetch_core_fields(peer["code"], year)
                peer["revenue"] = core.revenue
                peer["net_profit"] = core.net_profit
                peer["roe"] = core.roe
                peer["gross_margin"] = core.gross_margin
            except Exception:
                pass
            time.sleep(0.3)  # rate limiting

    except Exception as e:
        print(f"[DataFetcher] Peers warning: {e}")

    return peers
