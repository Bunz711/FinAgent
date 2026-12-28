"""
akshare data fetcher — 获取A股财报数据（新浪财经来源）

Fetches: 三大报表 + 财务指标 + 行业分类 + 行业均值
纯代码实现，不经过 LLM。
"""
from __future__ import annotations

import json
import os
import pickle
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from functools import partial
from pathlib import Path
from threading import Semaphore
from typing import Any, Callable, Optional

from filelock import FileLock, Timeout

# Rate limiting: 主数据流（三大报表/核心字段等）最多 4 并发，0.5s 间隔。
# peers 财务抓取用独立 _PEER_SEMAPHORE(2)，避免多 job 冷启动时
# peers 请求挤占主数据流名额导致 fetch 阶段互相拖累（实测第一波 150s+）。
_FETCH_SEMAPHORE = Semaphore(4)
_FETCH_STAGGER = 0.5
_PEER_SEMAPHORE = Semaphore(2)
_PEER_STAGGER = 0.3

# ── akshare 原始数据 TTL 缓存 ──
# 按 (接口, 股票/年份) 缓存原始 DataFrame，TTL 内命中直接读盘，
# 避免重复网络调用（多次分析同一只股票时尤其明显）。
_AK_CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "akshare_cache"
_AK_CACHE_TTL = int(os.getenv("AKSHARE_CACHE_TTL", "86400"))  # 默认 24h；0 = 关闭
# 行业成分股/行业列表变化不频繁，冷启动成本高（akshare 内部逐只爬取 40-80s），
# 单独用 7 天 TTL，降低重复分析的冷启动频率
_AK_CACHE_TTL_SLOW = 7 * 86400


def _cached_fetch(cache_key: str, fetch_fn: Callable, ttl: int | None = None):
    """
    TTL 文件缓存包装：{cache_key}.pkl，mtime 在 TTL 内直接命中。
    失败/异常不缓存（保留调用方的重试语义）。
    """
    effective_ttl = _AK_CACHE_TTL if ttl is None else ttl
    if _AK_CACHE_TTL <= 0 or effective_ttl <= 0:
        return fetch_fn()
    # Only public, raw provider responses belong here. No user input paths.
    if not cache_key or "/" in cache_key or "\\" in cache_key or "\x00" in cache_key:
        return fetch_fn()
    path = _AK_CACHE_DIR / f"{cache_key}.pkl"

    def read():
        try:
            if time.time() - path.stat().st_mtime < effective_ttl:
                with path.open("rb") as f:
                    return pickle.load(f)
        except FileNotFoundError:
            pass
        except Exception:
            print("[DataFetcher] 缓存无效，将重新获取")
        return None

    hit = read()
    if hit is not None:
        return hit
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = FileLock(str(path) + ".lock", timeout=120)
        lock.acquire()
    except Timeout:
        raise TimeoutError("行情缓存刷新超时") from None
    except OSError:
        return fetch_fn()
    try:
        # A different process may have refreshed the key while we waited.
        hit = read()
        if hit is not None:
            return hit
        data = fetch_fn()
        if data is not None and not getattr(data, "empty", False):
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                    tmp = Path(f.name)
                    pickle.dump(data, f)
                os.replace(tmp, path)
            except Exception:
                print("[DataFetcher] 缓存写入失败，保留本次数据")
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)
        return data
    finally:
        lock.release()


def _rate_limited(fn: Callable, *args):
    """Wrap a fetch function with semaphore + stagger + retry (指数退避)."""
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


def _rate_limited_peer(fn: Callable, *args):
    """peer 财务抓取专用限流：独立信号量，与主数据流互不挤占。"""
    with _PEER_SEMAPHORE:
        time.sleep(_PEER_STAGGER)
        last_err = None
        for attempt in range(2):
            try:
                return fn(*args)
            except Exception as e:
                last_err = e
                if attempt < 1:
                    time.sleep(1)
        raise last_err

import akshare as ak

# 抑制 akshare 内部 tqdm 进度条（stderr 刷屏且混淆日志；不影响功能）
os.environ.setdefault("TQDM_DISABLE", "1")

# ── akshare 兼容补丁（临时方案，akshare 上游修复 hidctype 解析后应移除） ──
# akshare 1.18.x 的资产负债表接口无法从东方财富 HTML 中解析 company_type
# （soup.find(id="hidctype") 返回 None）。对沪深 A 股正确值是 "4"。
# 防御式补丁：按代码前缀推导，应用失败仅告警，不拖垮整个 fetcher 模块。
try:
    import akshare.stock_feature.stock_three_report_em as _three_report
    _ORIG_COMPANY_TYPE_FN = _three_report._stock_balance_sheet_by_report_ctype_em

    def _company_type(symbol: str = "SH600519") -> str:
        s = str(symbol)
        if s.startswith(("SH", "SZ")):
            return "4"
        if s.startswith(("6", "0", "3", "2")):
            return "4"
        # 北交所（4/8 开头）等非沪深 A 股：companyType 不适用，交给原实现/留空
        try:
            return _ORIG_COMPANY_TYPE_FN(symbol=s)
        except Exception:
            return ""

    _three_report._stock_balance_sheet_by_report_ctype_em = _company_type
except Exception as _e:
    print(f"[DataFetcher] WARNING: akshare companyType 补丁应用失败（不影响其他功能）: {_e}")

from src.data_fetcher.evidence import MONEY, provider_value
from src.data_fetcher.period import fiscal_year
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
        df = _cached_fetch(
            f"ths_abstract_{stock_code}",
            lambda: ak.stock_financial_abstract_ths(
                symbol=stock_code, indicator="按报告期"),
        )
        if df is not None and not df.empty:
            date_col = _find_date_column(df, "stock_financial_abstract_ths")
            if date_col:
                # 显式升序排序，避免依赖 akshare 返回顺序（降序时 iloc[-1] 会取到最旧年报）
                df = df.sort_values(by=date_col, ascending=True)
                annual = df[df[date_col].astype(str).str.contains("-12-31", na=False)]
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
    automatic = year is None
    if automatic:
        year = _detect_latest_year(stock_code)
        print(f"[DataFetcher] 自动检测到最新年报年份: {year}")
    year = fiscal_year(year)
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
        # 行业静态基准默认全 None（_fetch_industry 暂不提供 PE/PB 基准）
        static_benchmarks = {"gross_margin": None, "net_margin": None, "roe": None,
                             "debt_ratio": None, "revenue_yoy": None}
        fetch_warnings: list[str] = []

        core_records, cash_records = {}, {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures: dict[str, Any] = {
                "core": pool.submit(_rate_limited, _fetch_core_fields, stock_code, year, core_records),
                "income": pool.submit(_rate_limited, _fetch_income_statement, stock_code, year),
                "balance": pool.submit(_rate_limited, _fetch_balance_sheet, stock_code, year),
                "cashflow": pool.submit(_rate_limited, _fetch_cash_flow, stock_code, year, cash_records),
                "ratios": pool.submit(_rate_limited, _fetch_key_ratios, stock_code, year),
                "historical": pool.submit(_rate_limited, _fetch_historical, stock_code, year),
                "industry": pool.submit(_rate_limited, _fetch_industry, stock_code),
            }

            # Collect results as they complete
            for name, fut in futures.items():
                try:
                    result = fut.result(timeout=30)
                except Exception as e:
                    # 部分失败写入告警（不阻断整条管线），由数据质量门控兜底
                    msg = f"{name} 数据获取失败: {e}"
                    print(f"  [DataFetcher] {msg}")
                    fetch_warnings.append(msg)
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
        # static_benchmarks 已在上面初始化，industry 成功时会被覆盖
        if ed.industry_name:
            ed.peers = _fetch_peers(stock_code, ed.industry_name, year)

        from src.tools.calculator import compute_industry_median_from_peers, update_benchmark_config

        iname = ed.industry_name
        dynamic_benchmarks = (compute_industry_median_from_peers(ed.peers)
                              if iname and iname != "未分类" else {})

        ed.industry_avg_gross_margin = dynamic_benchmarks.get("gross_margin") or static_benchmarks.get("gross_margin")
        ed.industry_avg_net_margin = dynamic_benchmarks.get("net_margin") or static_benchmarks.get("net_margin")
        ed.industry_avg_roe = dynamic_benchmarks.get("roe") or static_benchmarks.get("roe")
        ed.industry_avg_debt_ratio = static_benchmarks.get("debt_ratio")
        ed.industry_avg_revenue_yoy = static_benchmarks.get("revenue_yoy")

        from src.settings import accounts_enabled
        if automatic and dynamic_benchmarks and not accounts_enabled():
            try:
                update_benchmark_config(iname, dynamic_benchmarks)
                print(f"  [Memory] 行业 '{iname}' 基准值已保存到知识库")
            except Exception:
                pass  # Non-critical, don't block the pipeline

        wm.metadata.evidence = {**core_records, **cash_records}
        wm.extracted_data = ed
        if fetch_warnings:
            wm.checklist_warnings.extend(fetch_warnings)
        wm.stage = "FETCH_DONE"

    except Exception as e:
        wm.errors.append(f"Data fetch error: {e}")
        wm.stage = "FETCH_ERROR"

    return wm


# In-memory cache for stock_info_a_code_name() result (all A-share stock names)
_stock_name_cache: dict[str, str] = {}


def _em_info_with_retry(stock_code: str):
    """stock_individual_info_em 带重试（缓存 key 相同，_get_company_name 与
    _fetch_industry 共享，避免同一股票重复请求）。"""
    last_err = None
    for attempt in range(3):
        try:
            return ak.stock_individual_info_em(symbol=stock_code, timeout=10)
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(1)
    raise last_err


def _get_company_name(stock_code: str) -> str:
    """Get company name from stock code. Tries EM first, then THS-based full list as fallback."""
    # Source 1: East Money individual info (fast, single stock; TTL 缓存跨函数共享)
    try:
        df = _cached_fetch(
            f"individual_info_{stock_code}",
            lambda: _em_info_with_retry(stock_code),
        )
        name_row = df[df["item"] == "股票简称"]
        if not name_row.empty:
            raw = str(name_row["value"].values[0])
            # Some akshare sources return names with spaces (e.g. "五 粮 液")
            return raw.replace(" ", "")
    except Exception:
        pass  # fall through to full-list fallback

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
    """Convert 6-digit stock code to East Money format with SH/SZ/BJ prefix."""
    if stock_code.startswith(("SH", "SZ", "BJ")):
        return stock_code
    if stock_code.startswith(("4", "8")):
        return "BJ" + stock_code  # 北交所（43/83/87/88/92 开头）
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


def _pick_latest_year_row(df: Any, year: str):
    """
    从含报告日期的 DataFrame 中选取目标年的最新一期（优先 12-31 年报）。

    显式升序排序 + 目标年过滤 + 年报优先，杜绝：
    - 依赖 akshare 返回顺序（降序时 iloc[-1] 取到最旧一期）
    - 跨年取行（start_year 之后还有更新的期间时 iloc[-1] 取到次年数据）
    """
    date_col = _find_date_column(df, "pick_latest_year_row")
    if not date_col:
        return None
    df = df.sort_values(by=date_col, ascending=True)
    in_year = df[df[date_col].astype(str).str.startswith(year, na=False)]
    if in_year.empty:
        return None
    annual = in_year[in_year[date_col].astype(str).str.contains("-12-31", na=False)]
    if not annual.empty:
        return annual.iloc[-1]
    return in_year.iloc[-1]


def _get_col(row: Any, *names: str, is_pct: bool = False) -> Optional[float]:
    """
    Try multiple column names (Chinese then English), return first match.

    Args:
        is_pct: True 表示该字段是比率/百分比类指标（毛利率、ROE、增速等），
                统一归一化为小数（0-1）：
                - 字符串带 % 后缀（如 "91.8%"）→ 除以 100
                - 数值且 |值| > 1（百分点，如 91.8）→ 除以 100
                - |值| <= 1 → 视为已是小数，保持不变
                注意：_safe_float 不再对 % 后缀做除法，双重换算在此避免。
    """
    for n in names:
        v = row.get(n)
        if v is not None:
            is_str_pct = isinstance(v, str) and v.strip().endswith("%")
            val = _safe_float(v)
            if val is not None and is_pct:
                if is_str_pct or abs(val) > 1:
                    val = val / 100.0
            return val
    return None


def _safe_float(value: Any) -> Optional[float]:
    """
    Convert value to float safely, handling Chinese units (亿/万) and commas.
    NOTE: % 后缀只剥离符号不做除法（"150%" → 150.0），百分比→小数归一化
    统一由 _get_col(is_pct=True) 完成，避免双重换算。
    """
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            if v != v:
                return None
            return v
        s = str(value).strip().replace(",", "")
        if not s or s.lower() in ("nan", "none"):
            return None
        # Handle unit suffixes used by akshare 1.18.x 同花顺 API
        if s.endswith("亿"):
            v = float(s[:-1]) * 1e8
        elif s.endswith("万"):
            v = float(s[:-1]) * 1e4
        elif s.endswith("%"):
            v = float(s[:-1])
        else:
            v = float(s)
        if v != v:
            return None
        return v
    except (ValueError, TypeError):
        return None


def _fetch_core_fields(stock_code: str, year: str, records=None) -> CoreFinancials:
    """Fetch the 12 core fields from akshare."""
    core = CoreFinancials()

    def record(row, source, period, field, *names, is_pct=False):
        value = _get_col(row, *names, is_pct=is_pct)
        if value is not None and field in MONEY:
            value /= 1e8
        setattr(core, field, value)
        provider_value(records, stock_code, field, row, names, period, source, value)

    try:
        # Use akshare's financial indicator interface
        # stock_financial_abstract_ths: 同花顺财务摘要
        # Retry up to 3 times for transient network errors (IncompleteRead etc.)
        df = None
        for attempt in range(3):
            try:
                df = _cached_fetch(
                    f"ths_abstract_{stock_code}",
                    lambda: ak.stock_financial_abstract_ths(
                        symbol=stock_code, indicator="按报告期"),
                )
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

        # 行选择显式化：升序排序 + 目标年 12-31 精确匹配。
        # 年报缺失时不再静默回退到累计期间（如 9-30），避免部分期间数据冒充全年。
        df = df.sort_values(by=date_col, ascending=True)
        target_date = f"{year}-12-31"
        row = df[df[date_col].astype(str) == target_date]
        if row.empty:
            in_year = df[df[date_col].astype(str).str.startswith(year, na=False)]
            if not in_year.empty:
                print(f"[DataFetcher] WARNING: {year} 年度 12-31 年报缺失"
                      f"（仅找到 {str(in_year[date_col].iloc[-1])[:10]} 等报告期），"
                      f"核心字段留空，由数据质量门控处理")
            else:
                print(f"[DataFetcher] WARNING: 未找到 {year} 年的任何报告期数据")
            return core

        r = row.iloc[-1]

        read = partial(record, r, "stock_financial_abstract_ths", target_date)
        # Map fields - try old + new akshare column names
        # 比率字段统一经 is_pct 归一化为小数（0-1），不再用 roe>1 特判
        read("revenue", "营业总收入")
        read("net_profit", "归属母公司净利润", "净利润")
        read("roe", "净资产收益率", is_pct=True)
        read("eps", "每股收益", "基本每股收益")
        read("gross_margin", "销售毛利率", is_pct=True)
        read("net_margin", "销售净利率", is_pct=True)
        read("debt_ratio", "资产负债率", is_pct=True)
        # 同比增速与市盈率（部分数据源提供；缺失保持 None，由维度层降级处理）
        read("revenue_yoy", "营业总收入同比增长率", "营业收入同比增长率", is_pct=True)
        read("net_profit_yoy", "归属母公司净利润同比增长率",
             "归母净利润同比增长率", "净利润同比增长率", is_pct=True)
        read("pe_ratio", "市盈率", "市盈率(TTM)")

    except Exception as e:
        print(f"[DataFetcher] Core fields fetch warning: {e}")

    # Supplement with stock_financial_analysis_indicator
    try:
        df2 = _cached_fetch(
            f"analysis_indicator_{stock_code}_{year}",
            lambda: ak.stock_financial_analysis_indicator(
                symbol=stock_code, start_year=year),
        )
        if df2 is not None and not df2.empty:
            # 按目标年限定最新一期，避免 iloc[-1] 取到次年报告期
            latest = _pick_latest_year_row(df2, year)
            if latest is not None:
                period = str(latest[_find_date_column(df2)])[:10]
                read = partial(record, latest, "stock_financial_analysis_indicator", period)
                if core.gross_margin is None:
                    read("gross_margin", "销售毛利率", "销售毛利率(%)", is_pct=True)
                if core.net_margin is None:
                    read("net_margin", "销售净利率", "销售净利率(%)", is_pct=True)
                if core.debt_ratio is None:
                    read("debt_ratio", "资产负债率", "资产负债率(%)", is_pct=True)
                if core.current_ratio is None:
                    read("current_ratio", "流动比率")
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
    records=None,
) -> Optional[FinancialStatement]:
    """
    Generic financial statement fetcher.

    Flow: call akshare → find date column → filter by year → pick annual row
    → map columns via field_map.  Optional post_build callback for derived
    fields (e.g. free cash flow).
    """
    try:
        em_code = _to_em_symbol(stock_code)
        df = _cached_fetch(
            f"{source_name}_{em_code}",
            lambda: source_fn(symbol=em_code),
        )
        if df is None or df.empty:
            return None

        date_col = _find_date_column(df, source_name)
        if not date_col:
            return None

        # 显式升序排序 + 目标年 12-31 精确匹配；年报缺失时返回 None 并告警，
        # 不再回退到 9-30 等累计期间（避免部分期间数据冒充全年）。
        df = df.sort_values(by=date_col, ascending=True)
        year_rows = df[df[date_col].astype(str).str.startswith(year, na=False)]
        if year_rows.empty:
            return None

        annual = year_rows[year_rows[date_col].astype(str).str.contains("-12-31", na=False)]
        if annual.empty:
            print(f"[DataFetcher] {source_name} warning: {year} 年 12-31 年报缺失，"
                  f"跳过该报表（数据质量门控会体现完整度）")
            return None

        r = annual.iloc[-1]

        def _f(*names: str) -> Optional[float]:
            v = _get_col(r, *names)
            return v / 1e8 if v is not None else None  # 元 → 亿元

        kwargs = {"year": year}
        for attr_name, col_names in field_map:
            kwargs[attr_name] = _f(*col_names)
            if attr_name == "operating_cash_flow":
                provider_value(records, stock_code, attr_name, r, col_names, str(r[date_col])[:10],
                               source_name, kwargs[attr_name])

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


def _fetch_cash_flow(stock_code: str, year: str, records=None) -> Optional[FinancialStatement]:
    """Fetch cash flow statement for the given year."""
    return _fetch_statement(
        stock_code, year,
        source_fn=ak.stock_cash_flow_sheet_by_report_em,
        source_name="stock_cash_flow_sheet_by_report_em",
        field_map=_CASH_FLOW_FIELD_MAP,
        post_build=_cash_flow_post_build, records=records,
    )


def _fetch_key_ratios(stock_code: str, year: str) -> Optional[KeyRatios]:
    """Fetch key financial ratios."""
    try:
        df = _cached_fetch(
            f"analysis_indicator_{stock_code}_{year}",
            lambda: ak.stock_financial_analysis_indicator(symbol=stock_code, start_year=year),
        )
        if df is None or df.empty:
            return None

        # 按目标年限定最新一期（优先年报），避免跨年取到次年季度比率
        latest = _pick_latest_year_row(df, year)
        if latest is None:
            print(f"[DataFetcher] Key ratios warning: {year} 年数据为空")
            return None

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
            bvps=_get_col(latest, "每股净资产"),
            asset_turnover=_get_col(latest, "总资产周转率", "总资产周转率(次)"),
            inventory_turnover=_get_col(latest, "存货周转率", "存货周转率(次)"),
            revenue_yoy=_get_col(latest, "营业收入增长率", "主营业务收入增长率(%)", is_pct=True),
            net_profit_yoy=_get_col(latest, "净利润增长率", "净利润增长率(%)", is_pct=True),
        )
    except Exception as e:
        print(f"[DataFetcher] Key ratios warning: {e}")
        return None


def _fetch_historical(stock_code: str, year: str | None = None) -> tuple:
    """Fetch 4 years of historical data from stock_financial_abstract_ths.

    Returns (revenue, net_profit, roe, gross_margin, net_margin, debt_ratio).
    """
    try:
        df = None
        for attempt in range(3):
            try:
                df = _cached_fetch(
                    f"ths_abstract_{stock_code}",
                    lambda: ak.stock_financial_abstract_ths(
                        symbol=stock_code, indicator="按报告期"),
                )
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

        # Filter the raw multi-year cache BEFORE truncation. Unbounded reads are
        # retained only for source diagnostics and frozen benchmark fixtures.
        dates = df[date_col].astype(str)
        periods = dates.str.extract(r"^([1-9][0-9]{3})-12-31(?:[ T].*)?$", expand=False)
        eligible = periods.notna()
        if year is not None:
            eligible &= periods <= fiscal_year(year)
        recent = (df.assign(_period=periods).loc[eligible]
                  .drop_duplicates("_period", keep="last").sort_values("_period").tail(4))

        for _, r in recent.iterrows():
            yr = r["_period"]
            rev = _get_col(r, "营业总收入")
            np_ = _get_col(r, "归属母公司净利润", "净利润")
            # 比率统一经 is_pct 归一化为小数，与 core 量纲一致
            roe_val = _get_col(r, "净资产收益率", is_pct=True)
            gm = _get_col(r, "销售毛利率", is_pct=True)
            nm = _get_col(r, "销售净利率", is_pct=True)
            dr = _get_col(r, "资产负债率", is_pct=True)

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
        # Source 1: East Money API（与 _get_company_name 共享 individual_info 缓存）
        try:
            df_info = _cached_fetch(
                f"individual_info_{stock_code}",
                lambda: _em_info_with_retry(stock_code),
            )
        except Exception:
            df_info = None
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
            # Try to get industry financial data from akshare（TTL 缓存，行业成分列表不常变）
            df_ind = _cached_fetch(
                f"industry_info_{industry_name}",
                lambda: ak.stock_board_industry_info_em(symbol=industry_name),
                ttl=_AK_CACHE_TTL_SLOW,
            )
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
                df = _cached_fetch(
                    f"industry_cons_{industry_name}",
                    lambda: ak.stock_board_industry_cons_em(symbol=industry_name),
                    ttl=_AK_CACHE_TTL_SLOW,
                )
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
                "year": year,
                "name": peer_name,
                "revenue": None,
                "net_profit": None,
                "roe": None,
                "gross_margin": None,
                "debt_ratio": None,
            })

        # 并行抓取 peer 财务（独立 _PEER_SEMAPHORE 限流，不与主数据流抢名额）。
        # 之前是串行 4×(0.5s+请求+可能退避)，是 fetch 阶段最大拖累之一。
        def _fetch_peer_financials(peer: dict):
            try:
                core = _rate_limited_peer(_fetch_core_fields, peer["code"], year)
                peer["revenue"] = core.revenue
                peer["net_profit"] = core.net_profit
                peer["roe"] = core.roe
                peer["gross_margin"] = core.gross_margin
                peer["debt_ratio"] = core.debt_ratio
            except Exception as e:
                print(f"[DataFetcher] Peer {peer['code']} financials fetch failed: {e}")
            return peer

        with ThreadPoolExecutor(max_workers=4) as pool:
            peers[:4] = list(pool.map(_fetch_peer_financials, peers[:4]))

    except Exception as e:
        print(f"[DataFetcher] Peers warning: {e}")

    return peers
