"""Fiscal period boundaries. No inference about publication dates or restatements."""
import re
from dataclasses import replace

from src.data_fetcher.evidence import reconcile
from src.models.working_memory import ExtractedData, WorkingMemory
from src.tools.calculator import compute_industry_median_from_peers

HISTORIES = (
    "history_revenue", "history_net_profit", "history_roe",
    "history_gross_margin", "history_net_margin", "history_debt_ratio",
)
STATEMENTS = ("income_statement", "balance_sheet", "cash_flow", "key_ratios")


def fiscal_year(value) -> str:
    year = str(value)
    if not re.fullmatch(r"[1-9][0-9]{3}", year):
        raise ValueError("财年必须为四位年份")
    return year


def through_year(rows: list[dict], year: str) -> list[dict]:
    """Keep the last observation per valid year and return chronological copies."""
    valid = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            period = fiscal_year(row.get("year"))
        except ValueError:
            continue
        if period <= year:
            valid[period] = dict(row, year=period)
    return [valid[y] for y in sorted(valid)]


def scoped_peers(ed: ExtractedData) -> list[dict]:
    return [p for p in ed.peers if isinstance(p, dict) and str(p.get("year")) == ed.fiscal_year]


def restrict_period(wm: WorkingMemory, requested: str | None) -> WorkingMemory:
    """Apply the same gate to fresh fetches and preloaded snapshots, before quality checks."""
    ed = wm.extracted_data
    target = fiscal_year(requested or ed.fiscal_year)
    if fiscal_year(ed.fiscal_year) != target or (
        wm.report_meta.fiscal_year and fiscal_year(wm.report_meta.fiscal_year) != target
    ):
        raise ValueError("请求财年与财报财年不一致，已停止分析")

    # Keep the original input snapshot reusable across independent analyses.
    ed = replace(ed, fiscal_year=target)
    excluded = {}
    for field in HISTORIES:
        history = getattr(ed, field)
        selected = through_year(history, target)
        if len(selected) != len(history):
            excluded[field] = len(history) - len(selected)
        setattr(ed, field, selected)
    for field in STATEMENTS:
        statement = getattr(ed, field)
        if statement is not None and str(statement.year) != target:
            setattr(ed, field, None)
            excluded[field] = 1

    peers = scoped_peers(ed)
    if len(peers) != len(ed.peers):
        excluded["peers"] = len(ed.peers) - len(peers)
    ed.peers = peers
    ed.industry_peer_count = len(peers)
    # Precomputed medians may include excluded peers or undated cache entries.
    medians = compute_industry_median_from_peers(peers)
    for metric in ("gross_margin", "net_margin", "roe", "debt_ratio", "revenue_yoy"):
        setattr(ed, f"industry_avg_{metric}", medians.get(metric))
    years = {row["year"] for field in HISTORIES for row in getattr(ed, field)}
    audit = {"fiscal_year": target, "history_years": sorted(years), "excluded": excluded,
             "peer_sample_size": len(peers), "publication_dates_verified": False}
    records, coverage = reconcile(ed, wm.metadata.evidence)
    return replace(wm, extracted_data=ed, report_meta=replace(wm.report_meta, fiscal_year=target),
                   metadata=replace(wm.metadata, period_audit=audit, evidence=records,
                                    evidence_audit=coverage, narrative_audit={}),
                   dimension_results={}, fact_check=None, tool_call_log=[])
