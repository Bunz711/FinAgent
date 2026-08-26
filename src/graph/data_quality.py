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

    akshare 路径除 12 个核心字段外，还考核三张报表与关键比率的完整度——
    否则报表全部拉取失败时仍可能被判 100% 完整，误导后续维度分析。
    PDF 抽取路径只产出 core 字段，不参与报表完整度考核。
    """
    core = wm.extracted_data.core
    ed = wm.extracted_data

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

    if wm.report_meta.data_source == "akshare":
        CORE_FIELDS += [
            ("income_statement", ed.income_statement is not None),
            ("balance_sheet", ed.balance_sheet is not None),
            ("cash_flow", ed.cash_flow is not None),
            ("key_ratios", ed.key_ratios is not None),
        ]

    def _is_present(val) -> bool:
        return val is not None and val is not False

    fetched = sum(1 for _, val in CORE_FIELDS if _is_present(val))
    missing = [name for name, val in CORE_FIELDS if not _is_present(val)]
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
