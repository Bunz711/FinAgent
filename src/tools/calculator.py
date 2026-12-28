"""
Tool functions — 5 financial analysis tools for agent use.

All tools return dict results (not natural language) so the LLM
can use the exact numbers in its arguments, preventing hallucination.
"""
from __future__ import annotations

import json
import os
import threading
from filelock import FileLock
from datetime import datetime
from pathlib import Path
from typing import Optional

# ---- Industry benchmark cache ----
_BENCHMARK_CACHE: Optional[dict] = None
_BENCHMARK_FILE = Path(__file__).parent.parent.parent / "data" / "industry_benchmarks.json"
_BENCHMARK_LOCK = threading.Lock()


def _load_benchmark_config() -> dict:
    """Load industry benchmark config from JSON file."""
    global _BENCHMARK_CACHE
    with _BENCHMARK_LOCK:
        # Reopen the small, atomically replaced file to see writes by other processes.
        try:
            if _BENCHMARK_FILE.exists():
                with open(_BENCHMARK_FILE, "r", encoding="utf-8") as f:
                    _BENCHMARK_CACHE = json.load(f)
                    return _BENCHMARK_CACHE
        except Exception:
            pass
        _BENCHMARK_CACHE = {}
        return _BENCHMARK_CACHE


def load_benchmark_cache_info() -> dict:
    """
    Load cached industry knowledge snapshot (no side effects).

    Returns only the industry entries, excluding internal keys like '_updated'.
    Each entry includes a '_metric_count' field for quick cache assessment.
    """
    config = _load_benchmark_config()
    info = {}
    for k, v in config.items():
        if k.startswith("_"):
            continue
        entry = dict(v)
        metrics = {mk: mv for mk, mv in entry.items() if not mk.startswith("_") and mv is not None}
        entry["_metric_count"] = len(metrics)
        info[k] = entry
    return info


def _save_benchmark_config(data: dict):
    """Persist updated benchmark data to JSON file (Agent Memory write)."""
    global _BENCHMARK_CACHE
    with _BENCHMARK_LOCK:
        _BENCHMARK_CACHE = data
        os.makedirs(_BENCHMARK_FILE.parent, exist_ok=True)
        tmp_path = _BENCHMARK_FILE.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, _BENCHMARK_FILE)


def compute_industry_median_from_peers(peers: list[dict]) -> dict[str, Optional[float]]:
    """
    Compute industry median metrics from peer company data.
    This is the PRIMARY source of industry benchmarks — dynamic, data-backed.

    Args:
        peers: List of peer dicts from WorkingMemory.extracted_data.peers,
               each containing: {code, name, revenue, net_profit, roe, gross_margin}

    Returns:
        {metric_name: median_value} for each metric that has ≥ 2 valid peer values
    """
    if not peers or len(peers) < 2:
        return {}

    metrics = ["revenue", "net_profit", "roe", "gross_margin", "debt_ratio"]
    result: dict[str, Optional[float]] = {}

    for metric in metrics:
        values = []
        for p in peers:
            v = p.get(metric)
            if v is not None and isinstance(v, (int, float)):
                values.append(float(v))
        if len(values) >= 2:
            values.sort()
            mid = len(values) // 2
            if len(values) % 2 == 0:
                result[metric] = round((values[mid - 1] + values[mid]) / 2, 6)
            else:
                result[metric] = round(values[mid], 6)

    # Derive net_margin from net_profit/revenue (approximate)
    if "revenue" in result and "net_profit" in result:
        rev_med = result["revenue"]
        np_med = result["net_profit"]
        if rev_med and np_med and rev_med > 0:
            result["net_margin"] = round(np_med / rev_med, 6)

    return result


# ============================================================
# Tool 1: calculate_growth
# ============================================================
def calculate_growth(
    current_value: float,
    previous_value: float,
    periods: int = 1,
) -> dict:
    """
    Calculate growth rate between two values.

    Returns:
        {
            "current": 1505.60,
            "previous": 1302.36,
            "absolute_change": 203.24,
            "growth_rate": 0.156,        # 15.6% YoY
            "growth_rate_pct": "15.6%",
            "periods": 1,
            "cagr": 0.156                # Same as growth_rate when periods=1
        }
    """
    if previous_value == 0:
        return {
            "current": current_value,
            "previous": previous_value,
            "absolute_change": current_value,
            "growth_rate": None,
            "growth_rate_pct": "N/A (基数为0)",
            "periods": periods,
            "cagr": None,
            "error": "Previous value is zero, growth rate undefined",
        }

    absolute_change = current_value - previous_value
    growth_rate = absolute_change / abs(previous_value)

    note = ""
    if previous_value < 0:
        note = "基期为负，增长率方向解释需谨慎（如扭亏为盈）"

    # CAGR = (end/start)^(1/periods) - 1
    if periods > 0 and previous_value > 0 and current_value > 0:
        cagr = (current_value / previous_value) ** (1.0 / periods) - 1
    else:
        cagr = None

    return {
        "current": round(current_value, 4),
        "previous": round(previous_value, 4),
        "absolute_change": round(absolute_change, 4),
        "growth_rate": round(growth_rate, 6),
        "growth_rate_pct": f"{growth_rate * 100:.1f}%",
        "periods": periods,
        "cagr": round(cagr, 6) if cagr is not None else None,
        "cagr_pct": f"{cagr * 100:.1f}%" if cagr is not None else "N/A",
        "note": note,
    }


# ============================================================
# Tool 2: get_industry_benchmark
# ============================================================
def get_industry_benchmark(
    industry_name: str,
    metric: str,
    dynamic_values: Optional[dict] = None,
) -> dict:
    """
    Get industry average benchmark for a given metric.

    3-tier data source strategy:
      1. dynamic_values — 实时从同行 peer 数据计算的中位数（最可信，有溯源）
      2. data/industry_benchmarks.json — JSON 配置文件缓存（覆盖 40+ 行业）
      3. Hardcoded fallback — 仅作为最后兜底

    Args:
        industry_name: e.g. "白酒", "新能源电池"
        metric: e.g. "roe", "gross_margin", "revenue_yoy"
        dynamic_values: Optional dict from compute_industry_median_from_peers()

    Returns:
        {
            "industry": "白酒",
            "metric": "roe",
            "value": 0.120,
            "display_value": "12.0%",
            "source": "peer_median" | "json_config" | "fallback",
            "note": "calculated from 4 peers" | "loaded from industry_benchmarks.json" | "hardcoded fallback"
        }
    """
    # Tier 1: Dynamic computation from peer data (most trustworthy)
    if dynamic_values and metric in dynamic_values and dynamic_values[metric] is not None:
        value = dynamic_values[metric]
        return {
            "industry": industry_name,
            "metric": metric,
            "value": value,
            "display_value": _format_metric(value, metric),
            "source": "peer_median",
            "note": f"computed from peer company financials",
        }

    # Tier 2: JSON config file
    config = _load_benchmark_config()
    if industry_name in config:
        industry_data = config[industry_name]
        value = industry_data.get(metric)
        if value is not None:
            return {
                "industry": industry_name,
                "metric": metric,
                "value": value,
                "display_value": _format_metric(value, metric),
                "source": "json_config",
                "note": f"loaded from data/industry_benchmarks.json",
            }

    # Tier 3: NotFound
    available = sorted([k for k in config.keys() if not k.startswith("_")])
    return {
        "error": f"Industry '{industry_name}' not found in any data source",
        "available_industries": available[:20],
        "suggestion": "Run 'python -m src.main --stock <code>' to dynamically compute benchmarks from peer data, then save to data/industry_benchmarks.json",
    }


def update_benchmark_config(industry_name: str, metrics: dict[str, float]):
    """
    Update the JSON config file with newly computed benchmark values.
    Call this after dynamic peer computation to persist the results.

    Args:
        industry_name: Industry name
        metrics: {metric_name: value, ...} from compute_industry_median_from_peers()
    """
    _BENCHMARK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(_BENCHMARK_FILE) + ".lock", timeout=10):
        config = _load_benchmark_config()
        if industry_name not in config:
            config[industry_name] = {}
        config[industry_name].update(metrics)
        config["_updated"] = datetime.now().strftime("%Y-%m-%d")
        _save_benchmark_config(config)


def delete_benchmark_industry(industry_name: str) -> bool:
    """从行业基准缓存中删除一个行业，返回是否删除成功。"""
    _BENCHMARK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(_BENCHMARK_FILE) + ".lock", timeout=10):
        config = _load_benchmark_config()
        if industry_name not in config:
            return False
        del config[industry_name]
        config["_updated"] = datetime.now().strftime("%Y-%m-%d")
        _save_benchmark_config(config)
        return True


def _format_metric(value: float, metric: str) -> str:
    """Format a metric value for display."""
    ratio_metrics = {"gross_margin", "net_margin", "roe", "debt_ratio", "revenue_yoy", "net_profit_yoy"}
    if metric in ratio_metrics and abs(value) < 10:
        return f"{value * 100:.1f}%"
    return f"{value:.2f}"


# ============================================================
# Tool 3: validate_financial_number
# ============================================================
def validate_financial_number(
    claimed_value: float,
    source_value: float,
    tolerance: float = 0.01,
) -> dict:
    """
    Validate whether a claimed financial number matches the source data.

    Returns:
        {
            "valid": True/False,
            "claimed": 1505.60,
            "source": 1505.60,
            "absolute_diff": 0.0,
            "relative_diff": 0.0,
            "within_tolerance": True,
        }
    """
    if source_value == 0 and claimed_value == 0:
        return {
            "valid": True, "claimed": claimed_value, "source": source_value,
            "absolute_diff": 0.0, "relative_diff": 0.0,
            "within_tolerance": True,
        }
    if source_value == 0:
        return {
            "valid": False, "claimed": claimed_value, "source": source_value,
            "absolute_diff": claimed_value, "relative_diff": None,
            "within_tolerance": False,
            "error": "Source value is zero, cannot compute relative diff",
        }

    absolute_diff = abs(claimed_value - source_value)
    relative_diff = absolute_diff / abs(source_value)

    valid = relative_diff <= tolerance

    return {
        "valid": valid,
        "claimed": round(claimed_value, 4),
        "source": round(source_value, 4),
        "absolute_diff": round(absolute_diff, 4),
        "relative_diff": round(relative_diff, 6),
        "relative_diff_pct": f"{relative_diff * 100:.3f}%",
        "within_tolerance": valid,
        "tolerance": tolerance,
    }


# ============================================================
# Tool 4: get_historical_comparison
# ============================================================
def get_historical_comparison(
    history_data: list[dict],
    metric_name: str = "",
) -> dict:
    """
    Analyze historical trend from a list of {year, value} records.

    Returns:
        {
            "metric": "revenue",
            "data_points": [
                {"year": "2021", "value": 1095.0},
                {"year": "2022", "value": 1241.0},
                ...
            ],
            "min_year": "2021", "max_year": "2024",
            "min_value": 1095.0, "max_value": 1505.6,
            "trend": "up" | "down" | "flat",
            "overall_growth_rate": 0.375,
            "volatility": 0.12,  # std/mean
            "latest_change": 0.156,  # latest YoY
        }
    """
    if not history_data or len(history_data) < 2:
        return {"error": "Insufficient historical data (need at least 2 points)",
                "data_points": history_data}

    values = [d["value"] for d in history_data if d.get("value") is not None]
    years = [d["year"] for d in history_data]

    if not values:
        return {"error": "No valid values in historical data"}

    import statistics

    first = values[0]
    last = values[-1]
    overall_growth = (last - first) / abs(first) if first != 0 else None

    # Latest YoY change
    if len(values) >= 2:
        latest_change = (values[-1] - values[-2]) / abs(values[-2]) if values[-2] != 0 else None
    else:
        latest_change = None

    # Trend direction
    if len(values) >= 3:
        from statistics import linear_regression
        try:
            x = list(range(len(values)))
            slope, intercept = linear_regression(x, values)
            if slope > 0.001 * abs(values[-1]):
                trend = "up"
            elif slope < -0.001 * abs(values[-1]):
                trend = "down"
            else:
                trend = "flat"
        except Exception:
            trend = "up" if last > first else "down" if last < first else "flat"
    else:
        trend = "up" if last > first else "down" if last < first else "flat"

    # Volatility (coefficient of variation)
    if len(values) >= 2:
        mean_val = sum(values) / len(values)
        std_val = statistics.stdev(values) if len(values) >= 3 else (abs(values[1] - values[0]) / 2)
        volatility = std_val / abs(mean_val) if mean_val != 0 else 0
    else:
        volatility = 0

    return {
        "metric": metric_name,
        "data_points": history_data,
        "data_count": len(history_data),
        "min_value": round(min(values), 4),
        "max_value": round(max(values), 4),
        "first_value": round(first, 4),
        "last_value": round(last, 4),
        "trend": trend,
        "overall_growth_rate": round(overall_growth, 6) if overall_growth is not None else None,
        "overall_growth_pct": f"{overall_growth * 100:.1f}%" if overall_growth is not None else "N/A",
        "latest_change": round(latest_change, 6) if latest_change is not None else None,
        "latest_change_pct": f"{latest_change * 100:.1f}%" if latest_change is not None else "N/A",
        "volatility": round(volatility, 6),
    }


# ============================================================
# Tool 5: get_peer_comparison
# ============================================================
def get_peer_comparison(
    target_code: str,
    target_name: str,
    target_value: Optional[float],
    peers: list[dict],
    metric: str,
) -> dict:
    """
    Compare target company against peers on a specific metric.

    Args:
        target_code: Target stock code
        target_name: Target company name
        target_value: Target company's value for the metric
        peers: List of peer dicts with code, name, and metric values
        metric: Metric name (e.g., "roe", "gross_margin")

    Returns:
        Ranking + percentile information
    """
    if target_value is None:
        return {"error": f"Target value for {metric} is not available"}

    # Collect all valid peer values
    comparisons = []
    all_values = [target_value]

    if peers:
        for p in peers:
            peer_val = p.get(metric)
            if peer_val is not None:
                all_values.append(peer_val)
                comparisons.append({
                    "code": p.get("code", "?"),
                    "name": p.get("name", "?"),
                    "value": peer_val,
                })

    if len(all_values) < 2:
        return {
            "metric": metric,
            "target_company": {"code": target_code, "name": target_name, "value": target_value},
            "peers": comparisons,
            "target_rank": "1/1",
            "target_percentile": 1.0,
            "note": "Only one company with data",
        }

    # Sort: higher is better for most metrics
    all_values_sorted = sorted(all_values, reverse=True)
    # 浮点安全排名：index() 要求精确相等，浮点表示误差（如 0.30000000000000004）
    # 会抛 ValueError → 改用最近邻索引
    rank = min(range(len(all_values_sorted)),
               key=lambda i: abs(all_values_sorted[i] - target_value)) + 1
    percentile = (len(all_values) - rank) / (len(all_values) - 1) if len(all_values) > 1 else 1.0

    return {
        "metric": metric,
        "target_company": {
            "code": target_code,
            "name": target_name,
            "value": target_value,
        },
        "peers": sorted(comparisons, key=lambda x: x["value"] or 0, reverse=True),
        "target_rank": f"{rank}/{len(all_values)}",
        "target_percentile": round(percentile, 2),
        "is_top": rank == 1,
        "is_bottom": rank == len(all_values),
    }
