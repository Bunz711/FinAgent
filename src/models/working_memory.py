"""
Working Memory dataclasses + JSON Schema validation.
Central data structure shared by the analysis pipeline.
v4.0.1: five-dimension analysis replaces Bull/Bear debate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional


@dataclass
class ReportMeta:
    """Metadata about the report being analyzed."""
    company_name: str = ""
    stock_code: str = ""
    fiscal_year: str = ""
    data_source: str = "akshare"  # "akshare" | "pdf"
    fetch_timestamp: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class CoreFinancials:
    """12 core financial fields used as evaluation ground truth."""
    revenue: Optional[float] = None              # 营业总收入（亿元）
    revenue_yoy: Optional[float] = None           # 营收同比增速（小数）
    net_profit: Optional[float] = None            # 归母净利润（亿元）
    net_profit_yoy: Optional[float] = None        # 净利同比增速（小数）
    gross_margin: Optional[float] = None          # 毛利率（小数）
    net_margin: Optional[float] = None            # 净利率（小数）
    roe: Optional[float] = None                   # ROE（小数）
    debt_ratio: Optional[float] = None            # 资产负债率（小数）
    operating_cash_flow: Optional[float] = None   # 经营现金流（亿元）
    eps: Optional[float] = None                   # 每股收益（元）
    current_ratio: Optional[float] = None         # 流动比率
    pe_ratio: Optional[float] = None              # 市盈率


@dataclass
class FinancialStatement:
    """Container for one year of financial data (reused for IS/BS/CF)."""
    year: str = ""
    # Income statement (亿元)
    revenue: Optional[float] = None
    operating_cost: Optional[float] = None
    selling_expense: Optional[float] = None
    admin_expense: Optional[float] = None
    rd_expense: Optional[float] = None
    operating_profit: Optional[float] = None
    net_profit: Optional[float] = None
    net_profit_parent: Optional[float] = None

    # Balance sheet (亿元)
    total_assets: Optional[float] = None
    total_liabilities: Optional[float] = None
    equity_parent: Optional[float] = None
    cash_equivalents: Optional[float] = None
    inventory: Optional[float] = None
    accounts_receivable: Optional[float] = None

    # Cash flow (亿元)
    operating_cash_flow: Optional[float] = None
    investing_cash_flow: Optional[float] = None
    financing_cash_flow: Optional[float] = None
    capex: Optional[float] = None
    free_cash_flow: Optional[float] = None


@dataclass
class KeyRatios:
    """Key financial ratios for a given year."""
    year: str = ""
    gross_margin: Optional[float] = None
    net_margin: Optional[float] = None
    roe: Optional[float] = None
    roa: Optional[float] = None
    debt_ratio: Optional[float] = None
    current_ratio: Optional[float] = None
    quick_ratio: Optional[float] = None
    eps: Optional[float] = None
    bvps: Optional[float] = None
    asset_turnover: Optional[float] = None
    inventory_turnover: Optional[float] = None
    revenue_yoy: Optional[float] = None
    net_profit_yoy: Optional[float] = None


@dataclass
class ExtractedData:
    """All extracted financial data for the target company."""
    company_name: str = ""
    stock_code: str = ""
    fiscal_year: str = ""

    # Core 12 fields
    core: CoreFinancials = field(default_factory=CoreFinancials)

    # Latest fiscal year detailed data
    income_statement: Optional[FinancialStatement] = None
    balance_sheet: Optional[FinancialStatement] = None
    cash_flow: Optional[FinancialStatement] = None
    key_ratios: Optional[KeyRatios] = None

    # Historical data for trend analysis
    history_revenue: list[dict] = field(default_factory=list)
    history_net_profit: list[dict] = field(default_factory=list)
    history_roe: list[dict] = field(default_factory=list)
    history_gross_margin: list[dict] = field(default_factory=list)
    history_net_margin: list[dict] = field(default_factory=list)
    history_debt_ratio: list[dict] = field(default_factory=list)

    # Industry benchmarks
    industry_name: str = ""
    industry_avg_gross_margin: Optional[float] = None
    industry_avg_net_margin: Optional[float] = None
    industry_avg_roe: Optional[float] = None
    industry_avg_debt_ratio: Optional[float] = None
    industry_avg_revenue_yoy: Optional[float] = None
    industry_peer_count: int = 0

    # Peer comparison data
    peers: list[dict] = field(default_factory=list)

    # Raw field map for LLM source tracing
    raw_field_map: dict[str, Any] = field(default_factory=dict)


# ── v4.0.1 New Dataclasses ────────────────────────────────────────────────────

@dataclass
class DimensionAnalysis:
    """Analysis result for a single financial dimension from LLM."""
    dimension: str = ""                         # "growth"|"profitability"|"financial_health"|"operational_efficiency"|"valuation"
    summary: str = ""                           # 2-3 sentence overview
    key_metrics: list[dict] = field(default_factory=list)    # [{"name":"营收增速","field":"revenue_yoy","value":0.156,"unit":"%","assessment":"优秀"}]
    key_findings: list[str] = field(default_factory=list)    # 3-5 data-backed findings
    risk_flags: list[str] = field(default_factory=list)      # dimension-specific risks
    sentiment: str = "neutral"                  # "positive" | "negative" | "neutral"
    confidence: float = 0.0                     # 0.0-1.0
    raw_response: str = ""                      # original LLM JSON for debugging


@dataclass
class DataQualityReport:
    """Deterministic assessment of fetched data completeness (Stage 0 output)."""
    core_fields_total: int = 12
    core_fields_fetched: int = 0
    completeness_pct: float = 0.0               # 0.0-1.0
    missing_fields: list[str] = field(default_factory=list)
    reliability: str = "unknown"                # "high" | "medium" | "low" | "insufficient"
    anomaly_flags: list[str] = field(default_factory=list)  # code-detected anomalies

    def is_analysis_feasible(self) -> bool:
        """Completeness < 40% -> skip LLM analysis."""
        return self.completeness_pct >= 0.4


@dataclass
class FactCheckClaim:
    """One numeric claim extracted from LLM output and verified against source."""
    dimension: str = ""                         # which dimension produced this claim
    claim_text: str = ""                        # original LLM text snippet
    claimed_value: float = 0.0
    actual_value: Optional[float] = None
    field_path: str = ""                        # e.g. "core.revenue"
    status: str = ""                            # "verified" | "mismatch" | "unverifiable"
    relative_error: Optional[float] = None      # |claimed - actual| / |actual|


@dataclass
class FactCheckReport:
    """Aggregate fact-check results across all dimension analyses."""
    claims: list[FactCheckClaim] = field(default_factory=list)
    total_claims: int = 0
    verified_count: int = 0
    mismatch_count: int = 0
    unverifiable_count: int = 0
    accuracy_pct: float = 0.0

    @property
    def is_reliable(self) -> bool:
        return self.accuracy_pct >= 0.8


@dataclass
class AnalysisMetadata:
    """Per-run metadata for reproducibility and debugging."""
    run_id: str = ""                            # UUID
    timestamp: str = ""                         # ISO 8601
    model_a: str = ""                           # Provider A model name
    model_b: str = ""                           # Provider B model name
    temperature_a: float = 0.3
    temperature_b: float = 0.1
    data_completeness: float = 0.0              # from DataQualityReport
    fact_check_accuracy: float = 0.0            # from FactCheckReport
    evidence: dict[str, dict] = field(default_factory=dict)
    evidence_audit: dict[str, Any] = field(default_factory=dict)
    research: dict[str, Any] = field(default_factory=dict)
    narrative_audit: dict[str, Any] = field(default_factory=dict)
    period_audit: dict[str, Any] = field(default_factory=dict)
    missing_usage: int = 0
    total_tokens: int = 0
    elapsed_seconds: float = 0.0


# ── WorkingMemory ───────────────────────────────────────────────────────────

@dataclass
class WorkingMemory:
    """The complete working memory shared across the analysis pipeline."""
    report_meta: ReportMeta = field(default_factory=ReportMeta)
    extracted_data: ExtractedData = field(default_factory=ExtractedData)

    # Stage 0: Data quality assessment
    data_quality: Optional[DataQualityReport] = None

    # Stage 1: Five-dimension analysis results
    # Keys: "growth", "profitability", "financial_health", "operational_efficiency", "valuation"
    dimension_results: dict[str, DimensionAnalysis] = field(default_factory=dict)

    # Stage 2: Deterministic fact-checking results
    fact_check: Optional[FactCheckReport] = None

    # Metadata for reproducibility
    metadata: AnalysisMetadata = field(default_factory=AnalysisMetadata)

    # Pipeline status
    stage: str = "INIT"
    errors: list[str] = field(default_factory=list)
    tool_call_log: list[dict] = field(default_factory=list)
    checklist_warnings: list[str] = field(default_factory=list)
    total_tokens: int = 0
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict:
        """Serialize to dict for debugging/serialization."""
        import dataclasses
        return _dataclass_to_dict(self)

    def summary(self) -> str:
        """One-line summary of current stage and data availability."""
        has_data = self.extracted_data.company_name != ""
        dims = list(self.dimension_results.keys())
        fc_done = "yes" if self.fact_check else "no"
        return (
            f"WorkingMemory(stage={self.stage}, "
            f"company={self.extracted_data.company_name or 'N/A'}, "
            f"code={self.extracted_data.stock_code or 'N/A'}, "
            f"has_data={has_data}, "
            f"dimensions={dims}, "
            f"fact_check={fc_done})"
        )


def _dataclass_to_dict(obj: Any) -> Any:
    """Recursively convert dataclass to dict."""
    if obj is None:
        return None
    if hasattr(obj, '__dataclass_fields__'):
        import dataclasses
        return {k: _dataclass_to_dict(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, list):
        return [_dataclass_to_dict(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _dataclass_to_dict(v) for k, v in obj.items()}
    return obj


# --- Working Memory JSON Schema (v4.0.1) ---

WM_SCHEMA_DESCRIPTION = """
Working Memory structure (v4.0.1 five-dimension analysis):

{
  "report_meta": {
    "company_name": "...", "stock_code": "...",
    "fiscal_year": "2024", "data_source": "akshare | pdf"
  },
  "extracted_data": {
    "core": { "revenue": ..., "roe": ..., "gross_margin": ..., ... },
    "income_statement": { ... }, "balance_sheet": { ... }, "cash_flow": { ... },
    "history_revenue": [...], "history_roe": [...], ...,
    "industry_name": "...", "peers": [...]
  },
  "data_quality": {
    "core_fields_total": 12, "core_fields_fetched": 10,
    "completeness_pct": 0.83, "reliability": "high",
    "anomaly_flags": ["debt_ratio > 80%"]
  },
  "dimension_results": {
    "growth": {
      "dimension": "growth", "summary": "...",
      "key_findings": ["finding 1", "finding 2"],
      "risk_flags": [], "sentiment": "positive", "confidence": 0.85
    },
    "profitability": { ... }, "financial_health": { ... },
    "operational_efficiency": { ... }, "valuation": { ... }
  },
  "fact_check": {
    "total_claims": 15, "verified_count": 12,
    "mismatch_count": 1, "accuracy_pct": 0.80,
    "claims": [
      {"dimension": "growth", "field_path": "core.revenue",
       "claimed_value": 1505.6, "actual_value": 1505.6,
       "status": "verified", "relative_error": 0.0}
    ]
  }
}
"""
