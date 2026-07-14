"""
LangChain Tool wrappers for the 5 financial analysis tools.

Wraps existing tool logic from src/tools/calculator.py as @tool-decorated
functions so they can be used with ChatOpenAI.bind_tools() in agent subgraphs.
"""
from __future__ import annotations

from typing import Optional

from langchain_core.tools import tool
from langgraph.prebuilt import ToolNode

from src.tools.calculator import (
    calculate_growth as _calculate_growth,
    get_industry_benchmark as _get_industry_benchmark,
    get_historical_comparison as _get_historical_comparison,
    get_peer_comparison as _get_peer_comparison,
    validate_financial_number as _validate_financial_number,
)

# ── Source data cache for validate tool ────────────────────────────────
# Populated by agents.py before the agent subgraph runs.
# Maps field paths (e.g. "core.revenue", "extracted_data.core.revenue") to values.
_source_data: dict[str, float] = {}


def set_source_data(data: dict[str, float]):
    """Register source data snapshot for validate_financial_number_tool to reference."""
    global _source_data
    _source_data = data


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
    tolerance: float = 0.01,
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
        tolerance: Allowed relative difference (default 0.01 = 1%)

    Returns:
        Dict with valid flag, absolute_diff, relative_diff, and the actual source_value
    """
    # Resolve field_path: try as-is, with extracted_data. prefix, and by suffix
    source_value = _source_data.get(field_path)
    if source_value is None:
        source_value = _source_data.get(f"extracted_data.{field_path}")
    if source_value is None:
        # Try suffix match: e.g. "core.revenue" might be stored as "extracted_data.core.revenue"
        for k, v in _source_data.items():
            if k.endswith(f".{field_path}") or k.endswith(field_path):
                source_value = v
                break
    if source_value is None:
        return {
            "error": f"Unknown field_path: '{field_path}'. Available paths: {list(_source_data.keys())[:20]}"
        }
    # Normalize percentage vs decimal: source ratios are decimals (0.9118),
    # but LLM may claim either "91.2" (pct) or "0.912" (decimal).
    # Try both and use whichever yields the smaller relative difference.
    scaled_value = source_value * 100 if abs(source_value) < 10 else source_value / 100
    raw_diff = abs(claimed_value - source_value) / max(abs(source_value), 1e-9)
    scaled_diff = abs(claimed_value - scaled_value) / max(abs(scaled_value), 1e-9)
    compare_value = scaled_value if scaled_diff < raw_diff else source_value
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
