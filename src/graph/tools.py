"""
LangChain Tool wrappers for the 5 financial analysis tools.

Wraps existing tool logic from src/tools/calculator.py as @tool-decorated
functions so they can be used with ChatOpenAI.bind_tools() in agent subgraphs.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

from langchain_core.tools import tool
from langgraph.prebuilt import ToolNode

from src.graph.fact_check import CLAIM_TOLERANCE, PCT_FIELDS
from src.tools.calculator import (
    calculate_growth as _calculate_growth,
    get_industry_benchmark as _get_industry_benchmark,
    get_historical_comparison as _get_historical_comparison,
    get_peer_comparison as _get_peer_comparison,
    validate_financial_number as _validate_financial_number,
)

# ── Source data for validate tool ────────────────────────────────────────
# Set per analysis/dimension via source_data_context() so concurrent runs
# never share mutable state.
_source_data_ctx: ContextVar[dict[str, float]] = ContextVar("source_data", default={})


@contextmanager
def source_data_context(data: dict[str, float]):
    """Bind a source-data snapshot to the current execution context."""
    token = _source_data_ctx.set(data)
    try:
        yield
    finally:
        _source_data_ctx.reset(token)


@tool
def calculate_growth_tool(
    current_value: float,
    previous_value: float,
    periods: int = 1,
) -> dict:
    """
    Calculate growth rate between two financial values.

    Use this tool when you need to compute year-over-year growth rates,
    CAGR (compound annual growth rate), or absolute changes in financial metrics.

    Args:
        current_value: The current period value (e.g., this year's revenue in 亿元)
        previous_value: The previous period value (e.g., last year's revenue in 亿元)
        periods: Number of periods between the two values (default 1 for YoY)

    Returns:
        Dict with growth_rate, absolute_change, CAGR, and formatted percentage strings
    """
    return _calculate_growth(current_value, previous_value, periods)


@tool
def get_industry_benchmark_tool(
    industry_name: str,
    metric: str,
) -> dict:
    """
    Get the industry average benchmark for a specific financial metric.

    Use this tool to compare a company's performance against its industry peers.
    Data is sourced from dynamically computed peer medians and cached JSON config.

    Args:
        industry_name: The industry name (e.g., "白酒", "新能源电池")
        metric: The metric to look up (e.g., "roe", "gross_margin", "revenue_yoy",
                "net_margin", "debt_ratio")

    Returns:
        Dict with the benchmark value, display string, data source, and notes
    """
    return _get_industry_benchmark(industry_name, metric)


@tool
def validate_financial_number_tool(
    claimed_value: float,
    field_path: str,
    tolerance: float = CLAIM_TOLERANCE,
) -> dict:
    """
    Validate a claimed number against the actual source data by field path.
    Only pass the value you CLAIM; the tool looks up the true source value automatically.

    Use this to fact-check numbers in your arguments BEFORE writing them — if the
    number doesn't match the source, you should correct your argument.

    Args:
        claimed_value: The value you plan to claim in your argument
        field_path: The field path from the data context, e.g., "core.revenue",
                    "balance_sheet.cash_equivalents", "history_revenue"
        tolerance: Allowed relative difference (default matches fact-check)

    Returns:
        Dict with valid flag, absolute_diff, relative_diff, and the actual source_value
    """
    # Resolve field_path: try as-is, with extracted_data. prefix, and by suffix
    source = _source_data_ctx.get()
    source_value = source.get(field_path)
    if source_value is None:
        source_value = source.get(f"extracted_data.{field_path}")
    if source_value is None:
        # Try suffix match: e.g. "core.revenue" might be stored as "extracted_data.core.revenue"
        for k, v in source.items():
            if k.endswith(f".{field_path}") or k.endswith(field_path):
                source_value = v
                break
    if source_value is None:
        return {
            "error": f"Unknown field_path: '{field_path}'. Available paths: {list(source.keys())[:20]}"
        }
    # 归一化策略与事实核验（fact_check.PCT_FIELDS）保持一致：
    # 仅比率类字段允许"小数/百分点"两种表示（取较小误差）；
    # 非比率字段（营收、EPS、流动比率、PE、周转率等）不做 ×100 缩放，
    # 避免旧的 abs(source)<10 启发式在 1~10 区间的非比率指标上误放大。
    leaf = field_path.split(".")[-1]
    if leaf in PCT_FIELDS:
        scaled_value = source_value * 100
        raw_diff = abs(claimed_value - source_value) / max(abs(source_value), 1e-9)
        scaled_diff = abs(claimed_value - scaled_value) / max(abs(scaled_value), 1e-9)
        compare_value = scaled_value if scaled_diff < raw_diff else source_value
    else:
        compare_value = source_value
    return _validate_financial_number(claimed_value, compare_value, tolerance)


@tool
def get_historical_comparison_tool(
    history_data: list[dict],
    metric_name: str = "",
) -> dict:
    """
    Analyze historical trend from a list of {year, value} records.

    Use this tool to detect trends (up/down/flat), compute overall growth rates,
    volatility, and latest year-over-year changes for any financial metric.

    Args:
        history_data: List of dicts with 'year' and 'value' keys
            e.g., [{"year": "2021", "value": 1095.0}, {"year": "2022", "value": 1241.0}]
        metric_name: Name of the metric being analyzed (for display purposes)

    Returns:
        Dict with trend direction, overall_growth_rate, volatility, latest_change,
        and formatted percentage strings
    """
    return _get_historical_comparison(history_data, metric_name)


@tool
def get_peer_comparison_tool(
    target_code: str,
    target_name: str,
    target_value: Optional[float],
    peers: list[dict],
    metric: str,
) -> dict:
    """
    Compare a target company against its industry peers on a specific metric.

    Use this tool to rank a company among its competitors and determine its
    competitive position within the industry.

    Args:
        target_code: Target company stock code (e.g., "600519")
        target_name: Target company name (e.g., "贵州茅台")
        target_value: Target company's value for the metric
        peers: List of peer dicts, each with code, name, and the metric value
        metric: The metric name to compare (e.g., "roe", "gross_margin")

    Returns:
        Dict with ranking, percentile, and sorted peer comparisons
    """
    return _get_peer_comparison(target_code, target_name, target_value, peers, metric)


# Collect all tools into a list for bind_tools()
ALL_TOOLS = [
    calculate_growth_tool,
    get_industry_benchmark_tool,
    validate_financial_number_tool,
    get_historical_comparison_tool,
    get_peer_comparison_tool,
]

# Pre-built ToolNode for agent subgraphs
tool_node = ToolNode(ALL_TOOLS)
