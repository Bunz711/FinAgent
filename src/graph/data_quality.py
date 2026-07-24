"""
Data quality assessment — deterministic, 0 tokens.
Evaluates how complete the fetched data is before running expensive LLM analysis.
"""
from __future__ import annotations

from src.models.working_memory import DataQualityReport, WorkingMemory


def assess_data_quality(wm: WorkingMemory) -> DataQualityReport:
    """
    Check how many core fields are populated.
    Returns a DataQualityReport with completeness percentage and anomaly flags.
    """
    core = wm.extracted_data.core

    CORE_FIELDS = [
        ("revenue", core.revenue),
        ("revenue_yoy", core.revenue_yoy),
        ("net_profit", core.net_profit),
        ("net_profit_yoy", core.net_profit_yoy),
        ("gross_margin", core.gross_margin),
        ("net_margin", core.net_margin),
        ("roe", core.roe),
        ("debt_ratio", core.debt_ratio),
        ("operating_cash_flow", core.operating_cash_flow),
        ("eps", core.eps),
        ("current_ratio", core.current_ratio),
        ("pe_ratio", core.pe_ratio),
    ]

    fetched = sum(1 for _, val in CORE_FIELDS if val is not None)
    missing = [name for name, val in CORE_FIELDS if val is None]
    completeness = fetched / len(CORE_FIELDS) if CORE_FIELDS else 0.0

    if completeness >= 0.8:
        reliability = "high"
    elif completeness >= 0.6:
        reliability = "medium"
    elif completeness >= 0.4:
        reliability = "low"
    else:
        reliability = "insufficient"

    # Deterministic anomaly detection
    anomaly_flags = []
    if core.gross_margin is not None and core.gross_margin < 0:
        anomaly_flags.append("gross_margin_negative")
    if core.debt_ratio is not None and core.debt_ratio > 0.8:
        anomaly_flags.append(f"debt_ratio_high({core.debt_ratio:.1%})")
    if (core.net_profit is not None and core.revenue is not None
            and core.net_profit > core.revenue):
        anomaly_flags.append("net_profit_exceeds_revenue")
    if core.current_ratio is not None and core.current_ratio < 0.5:
        anomaly_flags.append(f"current_ratio_low({core.current_ratio:.2f})")

    return DataQualityReport(
        core_fields_total=len(CORE_FIELDS),
        core_fields_fetched=fetched,
        completeness_pct=completeness,
        missing_fields=missing,
        reliability=reliability,
        anomaly_flags=anomaly_flags,
    )
