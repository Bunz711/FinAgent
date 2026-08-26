"""
Data adapter: maps raw akshare data → WorkingMemory extracted_data format.
Also provides helper to build the data context string for LLM prompts.
"""
from __future__ import annotations

import json
from typing import Optional

from src.models.working_memory import (
    CoreFinancials, ExtractedData, FinancialStatement, KeyRatios,
    WorkingMemory,
)


def build_data_context(wm: WorkingMemory) -> str:
    """
    Build a structured text representation of extracted_data for LLM prompts.
    This is what agents read to form their arguments — they MUST reference
    the data in here, not invent numbers.
    """
    ed = wm.extracted_data
    core = ed.core
    ks = ed.income_statement
    bs = ed.balance_sheet
    cf = ed.cash_flow
    kr = ed.key_ratios

    lines = []
    lines.append(f"【公司信息】")
    lines.append(f"  公司名称: {ed.company_name}")
    lines.append(f"  股票代码: {ed.stock_code}")
    lines.append(f"  财年: {ed.fiscal_year}")
    lines.append(f"  行业: {ed.industry_name}")
    lines.append("")

    # Core 12 fields
    lines.append("【核心财务指标（12项）】")
    lines.append(f"  营业总收入: {_fmt(core.revenue, '亿元')}")
    lines.append(f"  营收同比增速: {_fmt_pct(core.revenue_yoy)}")
    lines.append(f"  归母净利润: {_fmt(core.net_profit, '亿元')}")
    lines.append(f"  净利同比增速: {_fmt_pct(core.net_profit_yoy)}")
    lines.append(f"  毛利率: {_fmt_pct(core.gross_margin)}")
    lines.append(f"  净利率: {_fmt_pct(core.net_margin)}")
    lines.append(f"  ROE: {_fmt_pct(core.roe)}")
    lines.append(f"  资产负债率: {_fmt_pct(core.debt_ratio)}")
    lines.append(f"  经营现金流: {_fmt(core.operating_cash_flow, '亿元')}")
    lines.append(f"  EPS: {_fmt(core.eps, '元')}")
    lines.append(f"  流动比率: {_fmt(core.current_ratio)}")
    lines.append(f"  市盈率(PE): {_fmt(core.pe_ratio)}")
    lines.append("")

    # Detailed income statement
    if ks:
        lines.append("【利润表（详细）】")
        lines.append(f"  年份: {ks.year}")
        lines.append(f"  营业总收入: {_fmt(ks.revenue, '亿元')}")
        lines.append(f"  营业总成本: {_fmt(ks.operating_cost, '亿元')}")
        lines.append(f"  销售费用: {_fmt(ks.selling_expense, '亿元')}")
        lines.append(f"  管理费用: {_fmt(ks.admin_expense, '亿元')}")
        lines.append(f"  研发费用: {_fmt(ks.rd_expense, '亿元')}")
        lines.append(f"  营业利润: {_fmt(ks.operating_profit, '亿元')}")
        lines.append(f"  归母净利润: {_fmt(ks.net_profit_parent, '亿元')}")
        lines.append("")

    # Balance sheet
    if bs:
        lines.append("【资产负债表（详细）】")
        lines.append(f"  总资产: {_fmt(bs.total_assets, '亿元')}")
        lines.append(f"  总负债: {_fmt(bs.total_liabilities, '亿元')}")
        lines.append(f"  归属母公司权益: {_fmt(bs.equity_parent, '亿元')}")
        lines.append(f"  货币资金: {_fmt(bs.cash_equivalents, '亿元')}")
        lines.append(f"  存货: {_fmt(bs.inventory, '亿元')}")
        lines.append(f"  应收账款: {_fmt(bs.accounts_receivable, '亿元')}")
        lines.append("")

    # Cash flow
    if cf:
        lines.append("【现金流量表（详细）】")
        lines.append(f"  经营活动现金流: {_fmt(cf.operating_cash_flow, '亿元')}")
        lines.append(f"  投资活动现金流: {_fmt(cf.investing_cash_flow, '亿元')}")
        lines.append(f"  筹资活动现金流: {_fmt(cf.financing_cash_flow, '亿元')}")
        lines.append(f"  资本开支: {_fmt(cf.capex, '亿元')}")
        lines.append(f"  自由现金流: {_fmt(cf.free_cash_flow, '亿元')}")
        lines.append("")

    # Key ratios
    if kr:
        lines.append("【关键财务比率】")
        lines.append(f"  毛利率: {_fmt_pct(kr.gross_margin)}")
        lines.append(f"  净利率: {_fmt_pct(kr.net_margin)}")
        lines.append(f"  ROE: {_fmt_pct(kr.roe)}")
        lines.append(f"  ROA: {_fmt_pct(kr.roa)}")
        lines.append(f"  资产负债率: {_fmt_pct(kr.debt_ratio)}")
        lines.append(f"  流动比率: {_fmt(kr.current_ratio)}")
        lines.append(f"  速动比率: {_fmt(kr.quick_ratio)}")
        lines.append(f"  EPS: {_fmt(kr.eps, '元')}")
        lines.append(f"  每股净资产: {_fmt(kr.bvps, '元')}")
        lines.append(f"  总资产周转率: {_fmt(kr.asset_turnover)}")
        lines.append(f"  存货周转率: {_fmt(kr.inventory_turnover)}")
        if kr.revenue_yoy is not None:
            lines.append(f"  营收同比增速: {_fmt_pct(kr.revenue_yoy)}")
        if kr.net_profit_yoy is not None:
            lines.append(f"  净利同比增速: {_fmt_pct(kr.net_profit_yoy)}")
        lines.append("")

    # Historical trends
    if ed.history_revenue:
        lines.append("【历史营收趋势】")
        for item in ed.history_revenue:
            lines.append(f"  {item['year']}: {_fmt(item.get('value'), '亿元')}")
        lines.append("")

    if ed.history_net_profit:
        lines.append("【历史净利趋势】")
        for item in ed.history_net_profit:
            lines.append(f"  {item['year']}: {_fmt(item.get('value'), '亿元')}")
        lines.append("")

    if ed.history_roe:
        lines.append("【历史ROE趋势】")
        for item in ed.history_roe:
            lines.append(f"  {item['year']}: {_fmt_pct(item.get('value'))}")
        lines.append("")

    if ed.history_gross_margin:
        lines.append("【历史毛利率趋势】")
        for item in ed.history_gross_margin:
            lines.append(f"  {item['year']}: {_fmt_pct(item.get('value'))}")
        lines.append("")

    # Industry benchmarks
    lines.append("【行业基准】")
    lines.append(f"  行业: {ed.industry_name}")
    lines.append(f"  行业平均毛利率: {_fmt_pct(ed.industry_avg_gross_margin)}")
    lines.append(f"  行业平均净利率: {_fmt_pct(ed.industry_avg_net_margin)}")
    lines.append(f"  行业平均ROE: {_fmt_pct(ed.industry_avg_roe)}")
    lines.append(f"  行业平均资产负债率: {_fmt_pct(ed.industry_avg_debt_ratio)}")
    lines.append(f"  行业可比公司数量: {ed.industry_peer_count}")
    lines.append("")

    # Peers
    if ed.peers:
        lines.append("【同行可比公司】")
        for p in ed.peers:
            lines.append(
                f"  {p['name']}({p['code']}): "
                f"营收={_fmt(p.get('revenue'), '亿元')}, "
                f"净利={_fmt(p.get('net_profit'), '亿元')}, "
                f"ROE={_fmt_pct(p.get('roe'))}, "
                f"毛利率={_fmt_pct(p.get('gross_margin'))}"
            )
        lines.append("")

    # Compact field path reference — copy paths exactly for source_field
    lines.append("【字段路径（source_field 照抄以下路径，勿编造）】")
    paths = [
        "extracted_data.core: revenue | revenue_yoy | net_profit | net_profit_yoy | gross_margin | net_margin | roe | debt_ratio | operating_cash_flow | eps | current_ratio | pe_ratio",
    ]
    if ks:
        paths.append("extracted_data.income_statement: revenue | operating_cost | selling_expense | admin_expense | rd_expense | operating_profit | net_profit | net_profit_parent")
    if bs:
        paths.append("extracted_data.balance_sheet: total_assets | total_liabilities | equity_parent | cash_equivalents | inventory | accounts_receivable")
    if cf:
        paths.append("extracted_data.cash_flow: operating_cash_flow | investing_cash_flow | financing_cash_flow | capex | free_cash_flow")
    if kr:
        paths.append("extracted_data.key_ratios: gross_margin | net_margin | roe | roa | debt_ratio | current_ratio | quick_ratio | eps | bvps | asset_turnover | inventory_turnover | revenue_yoy | net_profit_yoy")
    paths.extend([
        "extracted_data.history_revenue | history_net_profit | history_roe | history_gross_margin | history_net_margin | history_debt_ratio",
    ])
    for p in paths:
        lines.append(f"  {p}")
    lines.append("  用法: source_field: [\"extracted_data.core.revenue\", \"extracted_data.core.roe\"]")

    return "\n".join(lines)


def _fmt(value: Optional[float], unit: str = "") -> str:
    """Format a value for display."""
    if value is None:
        return "N/A"
    if unit:
        return f"{value:.2f}{unit}"
    return f"{value:.2f}"


def _fmt_pct(value: Optional[float]) -> str:
    """Format a ratio as percentage."""
    if value is None:
        return "N/A"
    return f"{value * 100:.1f}%"


def _round2(value: Optional[float]) -> Optional[float]:
    """Round to 2 decimal places for clean financial JSON output."""
    if value is None:
        return None
    return round(value, 2)


def _pct(value: Optional[float]) -> Optional[float]:
    """百分比字段引用值：小数(0-1) → 百分点（与 key_metrics 的 unit:"%" 对齐）。"""
    if value is None:
        return None
    return round(value * 100, 2)


# ── v4.0.1: Dimension-specific context builders ────────────────────────────────
# Each builder returns a focused text block for one dimension.
# Data is injected directly as formatted text — no source_field paths needed.

def build_growth_context(wm: WorkingMemory) -> str:
    """Build growth dimension data block."""
    ed = wm.extracted_data
    core = ed.core
    kr = ed.key_ratios
    # core 的 yoy 字段缺失时降级到 key_ratios（akshare 摘要接口可能不提供）
    revenue_yoy = core.revenue_yoy if core.revenue_yoy is not None else (kr.revenue_yoy if kr else None)
    net_profit_yoy = (core.net_profit_yoy if core.net_profit_yoy is not None
                      else (kr.net_profit_yoy if kr else None))
    lines = [
        f"公司: {ed.company_name} ({ed.stock_code}) | 财年: {ed.fiscal_year}",
        f"行业: {ed.industry_name}",
        "",
        f"营业总收入: {_fmt(core.revenue, '亿元')}",
        f"营收同比增速: {_fmt_pct(revenue_yoy)}",
        f"归母净利润: {_fmt(core.net_profit, '亿元')}",
        f"净利同比增速: {_fmt_pct(net_profit_yoy)}",
        f"EPS: {_fmt(core.eps, '元')}",
        f"行业平均营收增速: {_fmt_pct(ed.industry_avg_revenue_yoy)}",
        "",
    ]
    if ed.history_revenue:
        lines.append("历史营收趋势: " +
            ", ".join(f"{d['year']}:{d['value']:.0f}亿" for d in ed.history_revenue))
    if ed.history_net_profit:
        lines.append("历史净利趋势: " +
            ", ".join(f"{d['year']}:{d['value']:.0f}亿" for d in ed.history_net_profit))
    if ed.history_roe:
        lines.append("历史ROE趋势: " +
            ", ".join(f"{d['year']}:{_fmt_pct(d['value'])}" for d in ed.history_roe))
    # Exact values for key_metrics copy-paste
    lines.append("")
    lines.append("【数据引用区 — key_metrics 中直接复制以下 field 和 value，不要修改】")
    lines.append(json.dumps({
        "revenue": _round2(core.revenue),
        "revenue_yoy": _pct(revenue_yoy),
        "net_profit": _round2(core.net_profit),
        "net_profit_yoy": _pct(net_profit_yoy),
    }, ensure_ascii=False))
    return "\n".join(lines)


def build_profitability_context(wm: WorkingMemory) -> str:
    """Build profitability dimension data block."""
    ed = wm.extracted_data
    core = ed.core
    kr = ed.key_ratios
    lines = [
        f"公司: {ed.company_name} ({ed.stock_code}) | 财年: {ed.fiscal_year}",
        f"行业: {ed.industry_name}",
        "",
        f"毛利率: {_fmt_pct(core.gross_margin)}",
        f"净利率: {_fmt_pct(core.net_margin)}",
        f"ROE: {_fmt_pct(core.roe)}",
        f"ROA: {_fmt_pct(kr.roa) if kr else 'N/A'}",
        f"经营现金流: {_fmt(core.operating_cash_flow, '亿元')}",
        f"净利润: {_fmt(core.net_profit, '亿元')}",
        f"行业平均毛利率: {_fmt_pct(ed.industry_avg_gross_margin)}",
        f"行业平均净利率: {_fmt_pct(ed.industry_avg_net_margin)}",
        f"行业平均ROE: {_fmt_pct(ed.industry_avg_roe)}",
        "",
    ]
    if ed.history_gross_margin:
        lines.append("历史毛利率趋势: " +
            ", ".join(f"{d['year']}:{_fmt_pct(d['value'])}" for d in ed.history_gross_margin))
    if ed.history_net_margin:
        lines.append("历史净利率趋势: " +
            ", ".join(f"{d['year']}:{_fmt_pct(d['value'])}" for d in ed.history_net_margin))
    lines.append("")
    lines.append("【数据引用区 — key_metrics 中直接复制以下 field 和 value，不要修改】")
    lines.append(json.dumps({
        "gross_margin": _pct(core.gross_margin), "net_margin": _pct(core.net_margin),
        "roe": _pct(core.roe),
        "operating_cash_flow": _round2(core.operating_cash_flow),
        "net_profit": _round2(core.net_profit),
    }, ensure_ascii=False))
    return "\n".join(lines)


def build_financial_health_context(wm: WorkingMemory) -> str:
    """Build financial health dimension data block."""
    ed = wm.extracted_data
    core = ed.core
    kr = ed.key_ratios
    bs = ed.balance_sheet
    cf = ed.cash_flow
    lines = [
        f"公司: {ed.company_name} ({ed.stock_code}) | 财年: {ed.fiscal_year}",
        "",
        f"资产负债率: {_fmt_pct(core.debt_ratio)}",
        f"流动比率: {_fmt(core.current_ratio)}",
        f"速动比率: {_fmt(kr.quick_ratio) if kr else 'N/A'}",
        f"EPS: {_fmt(core.eps, '元')}",
        f"行业平均资产负债率: {_fmt_pct(ed.industry_avg_debt_ratio)}",
        "",
    ]
    if bs:
        lines.extend([
            f"总资产: {_fmt(bs.total_assets, '亿元')}",
            f"总负债: {_fmt(bs.total_liabilities, '亿元')}",
            f"归母权益: {_fmt(bs.equity_parent, '亿元')}",
            f"货币资金: {_fmt(bs.cash_equivalents, '亿元')}",
            f"存货: {_fmt(bs.inventory, '亿元')}",
            f"应收账款: {_fmt(bs.accounts_receivable, '亿元')}",
            "",
        ])
    if cf:
        lines.extend([
            f"经营现金流: {_fmt(cf.operating_cash_flow, '亿元')}",
            f"投资现金流: {_fmt(cf.investing_cash_flow, '亿元')}",
            f"筹资现金流: {_fmt(cf.financing_cash_flow, '亿元')}",
            f"自由现金流: {_fmt(cf.free_cash_flow, '亿元')}",
            "",
        ])
    if ed.history_debt_ratio:
        lines.append("历史资产负债率趋势: " +
            ", ".join(f"{d['year']}:{_fmt_pct(d['value'])}" for d in ed.history_debt_ratio))
    lines.append("")
    lines.append("【数据引用区 — key_metrics 中直接复制以下 field 和 value】")
    lines.append(json.dumps({
        "debt_ratio": _pct(core.debt_ratio), "current_ratio": _round2(core.current_ratio),
        "operating_cash_flow": _round2(core.operating_cash_flow),
    }, ensure_ascii=False))
    return "\n".join(lines)


def build_operational_efficiency_context(wm: WorkingMemory) -> str:
    """Build operational efficiency dimension data block."""
    ed = wm.extracted_data
    core = ed.core
    kr = ed.key_ratios
    ik = ed.income_statement
    lines = [
        f"公司: {ed.company_name} ({ed.stock_code}) | 财年: {ed.fiscal_year}",
        "",
        f"资产周转率: {_fmt(kr.asset_turnover) if kr else 'N/A'}",
        f"存货周转率: {_fmt(kr.inventory_turnover) if kr else 'N/A'}",
        "",
    ]
    if ik and core.revenue:
        lines.extend([
            f"营收: {_fmt(core.revenue, '亿元')}",
            f"销售费用: {_fmt(ik.selling_expense, '亿元')} | 费用率: {_fmt_pct(ik.selling_expense / core.revenue) if ik.selling_expense and core.revenue else 'N/A'}",
            f"管理费用: {_fmt(ik.admin_expense, '亿元')} | 费用率: {_fmt_pct(ik.admin_expense / core.revenue) if ik.admin_expense and core.revenue else 'N/A'}",
            f"研发费用: {_fmt(ik.rd_expense, '亿元')} | 费用率: {_fmt_pct(ik.rd_expense / core.revenue) if ik.rd_expense and core.revenue else 'N/A'}",
        ])
    if ed.peers:
        lines.append("")
        lines.append("同行公司: " + ", ".join(
            f"{p['name']}({p['code']})" for p in ed.peers[:5]))
    lines.append("")
    lines.append("【数据引用区 — key_metrics 中直接复制以下 field 和 value】")
    lines.append(json.dumps({
        "asset_turnover": _round2(kr.asset_turnover) if kr else None,
        "inventory_turnover": _round2(kr.inventory_turnover) if kr else None,
    }, ensure_ascii=False))
    return "\n".join(lines)


def build_valuation_context(wm: WorkingMemory) -> str:
    """Build valuation dimension data block."""
    ed = wm.extracted_data
    core = ed.core
    kr = ed.key_ratios
    # core 的净利增速缺失时降级到 key_ratios
    net_profit_yoy = (core.net_profit_yoy if core.net_profit_yoy is not None
                      else (kr.net_profit_yoy if kr else None))
    lines = [
        f"公司: {ed.company_name} ({ed.stock_code}) | 财年: {ed.fiscal_year}",
        "",
        f"PE: {_fmt(core.pe_ratio)}",
        f"EPS: {_fmt(core.eps, '元')}",
        f"每股净资产: {_fmt(kr.bvps, '元') if kr else 'N/A'}",
        f"净利润增速: {_fmt_pct(net_profit_yoy)}",
        f"ROE: {_fmt_pct(core.roe)}",
        "",
    ]
    if ed.history_net_profit:
        lines.append("历史净利趋势: " +
            ", ".join(f"{d['year']}:{d['value']:.0f}亿" for d in ed.history_net_profit))
    lines.append("")
    lines.append("【数据引用区 — key_metrics 中直接复制以下 field 和 value】")
    lines.append(json.dumps({
        "pe_ratio": _round2(core.pe_ratio), "eps": _round2(core.eps),
        "net_profit_yoy": _pct(net_profit_yoy), "roe": _pct(core.roe),
    }, ensure_ascii=False))
    return "\n".join(lines)


# Dimension context builder registry
DIMENSION_CONTEXT_BUILDERS = {
    "growth": build_growth_context,
    "profitability": build_profitability_context,
    "financial_health": build_financial_health_context,
    "operational_efficiency": build_operational_efficiency_context,
    "valuation": build_valuation_context,
}
