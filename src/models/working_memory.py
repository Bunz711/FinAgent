"""
Working Memory dataclass + JSON Schema validation.
Central data structure shared by all agents and the orchestrator.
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
    """12 core financial fields used for evaluation ground truth."""
    revenue: Optional[float] = None              # 营业总收入（亿元）
    revenue_yoy: Optional[float] = None           # 营收同比增速
    net_profit: Optional[float] = None            # 归母净利润（亿元）
    net_profit_yoy: Optional[float] = None        # 净利同比增速
    gross_margin: Optional[float] = None          # 毛利率
    net_margin: Optional[float] = None            # 净利率
    roe: Optional[float] = None                   # ROE
    debt_ratio: Optional[float] = None            # 资产负债率
    operating_cash_flow: Optional[float] = None   # 经营现金流（亿元）
    eps: Optional[float] = None                   # 每股收益
    current_ratio: Optional[float] = None         # 流动比率
    pe_ratio: Optional[float] = None              # 市盈率


@dataclass
class FinancialStatement:
    """Container for one year of financial data."""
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
    history_revenue: list[dict] = field(default_factory=list)       # [{year, value}, ...]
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
    peers: list[dict] = field(default_factory=list)  # [{code, name, revenue, net_profit, roe, gross_margin}, ...]

    # Raw field map for LLM source tracing
    raw_field_map: dict[str, Any] = field(default_factory=dict)


@dataclass
class Argument:
    """A single argument from Bull or Bear with evidence and source."""
    index: int = 0
    claim: str = ""                               # 论点陈述
    evidence: str = ""                             # 证据详情
    source_field: list[str] = field(default_factory=list)  # extracted_data 中的源字段
    sentiment: str = "neutral"                     # positive / negative / neutral
    confidence: float = 0.0                        # 0-1
    refutes_bull_argument_index: Optional[int] = None  # Bear 反驳 Bull 的哪条论点


@dataclass
class AgentView:
    """The complete view from one agent (Bull or Bear)."""
    agent: str = ""                               # "bull" or "bear"
    model: str = ""                               # "deepseek-chat" or "gpt-4o"
    overall_sentiment: str = ""                   # "看多" / "看空" / "谨慎看多" / "谨慎看空"
    round: int = 1
    arguments: list[Argument] = field(default_factory=list)
    raw_response: str = ""                        # 原始 LLM 输出，用于调试


@dataclass
class ReviewerJudgment:
    """Reviewer's arbitration result."""
    overall_sentiment: str = ""                   # 最终判断
    confidence: float = 0.0                       # 0-1, <0.5 必须标注
    verified_arguments: list[dict] = field(default_factory=list)   # 验证通过的论点 [{agent, argument_index, claim, verification_note}]
    rejected_arguments: list[dict] = field(default_factory=list)  # [{index, reason}, ...]
    risk_flags: list[str] = field(default_factory=list)           # 风险标记
    core_insight: str = ""                        # 核心洞察
    model: str = ""                               # "gpt-4o"
    raw_response: str = ""


@dataclass
class WorkingMemory:
    """The complete working memory shared across the analysis pipeline."""
    report_meta: ReportMeta = field(default_factory=ReportMeta)
    extracted_data: ExtractedData = field(default_factory=ExtractedData)

    # Debate records
    bull_view_r1: Optional[AgentView] = None
    bear_view_r1: Optional[AgentView] = None
    bull_view_r2: Optional[AgentView] = None
    bear_view_r2: Optional[AgentView] = None

    # Reviewer
    reviewer_judgment: Optional[ReviewerJudgment] = None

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
        return (
            f"WorkingMemory(stage={self.stage}, "
            f"company={self.extracted_data.company_name or 'N/A'}, "
            f"code={self.extracted_data.stock_code or 'N/A'}, "
            f"has_data={has_data}, "
            f"bull_r1={'yes' if self.bull_view_r1 else 'no'}, "
            f"bear_r1={'yes' if self.bear_view_r1 else 'no'}, "
            f"reviewed={'yes' if self.reviewer_judgment else 'no'})"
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


# --- Working Memory JSON Schema (for LLM consumption) ---

WM_SCHEMA_DESCRIPTION = """
Working Memory 结构说明（供 Agent 理解数据结构）：

{
  "report_meta": {
    "company_name": "公司名称",
    "stock_code": "股票代码",
    "fiscal_year": "财年",
    "data_source": "akshare 或 pdf",
    "fetch_timestamp": "提取时间"
  },
  "extracted_data": {
    "company_name": "...",
    "stock_code": "...",
    "fiscal_year": "2024",
    "core": {
      "revenue": 营业总收入(亿元),
      "revenue_yoy": 营收同比增速(小数),
      "net_profit": 归母净利润(亿元),
      "net_profit_yoy": 净利同比增速(小数),
      "gross_margin": 毛利率(小数),
      "net_margin": 净利率(小数),
      "roe": ROE(小数),
      "debt_ratio": 资产负债率(小数),
      "operating_cash_flow": 经营现金流(亿元),
      "eps": 每股收益(元),
      "current_ratio": 流动比率,
      "pe_ratio": 市盈率
    },
    "income_statement": { "year": "2024", "revenue": ..., ... },
    "balance_sheet": { "year": "2024", ... },
    "cash_flow": { "year": "2024", ... },
    "key_ratios": { "year": "2024", ... },
    "history_revenue": [{"year": "2021", "value": ...}, ...],
    "history_net_profit": [...],
    "history_roe": [...],
    "history_gross_margin": [...],
    "industry_name": "行业名称",
    "industry_avg_gross_margin": ...,
    "industry_avg_net_margin": ...,
    "industry_avg_roe": ...,
    "industry_avg_debt_ratio": ...,
    "industry_avg_revenue_yoy": ...,
    "industry_peer_count": ...,
    "peers": [{"code": "...", "name": "...", "revenue": ..., ...}, ...]
  },
  "bull_view_r1": {
    "agent": "bull",
    "model": "deepseek-chat",
    "overall_sentiment": "看多" | "谨慎看多",
    "round": 1,
    "arguments": [{
      "index": 1,
      "claim": "论点陈述",
      "evidence": "数据支撑",
      "source_field": ["extracted_data.core.roe", ...],
      "sentiment": "positive",
      "confidence": 0.85
    }, ...]
  },
  "bear_view_r1": {
    "agent": "bear",
    "model": "gpt-4o",
    "overall_sentiment": "看空" | "谨慎看多",
    "round": 1,
    "arguments": [{
      "index": 1,
      "claim": "...",
      "evidence": "...",
      "source_field": [...],
      "sentiment": "negative",
      "confidence": 0.7,
      "refutes_bull_argument_index": 1   // 如果反驳Bull论点#1
    }, ...]
  },
  "reviewer_judgment": {
    "overall_sentiment": "看多" | "看空" | "中性",
    "confidence": 0.85,
    "verified_arguments": [1, 3, 5],
    "rejected_arguments": [{"index": 2, "reason": "..."}],
    "risk_flags": ["风险1", "风险2"],
    "core_insight": "核心洞察文字",
    "model": "gpt-4o"
  }
}
"""
