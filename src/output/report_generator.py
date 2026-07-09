"""
Markdown Report Generator — transforms WorkingMemory into a readable
investment research report (no raw JSON output).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from src.models.working_memory import (
    AgentView, Argument, KeyRatios, ReviewerJudgment, WorkingMemory,
)


def render_markdown_report(wm: WorkingMemory) -> str:
    """
    Generate a structured Markdown investment research report from WM.

    Sections:
    1. Header + metadata
    2. Core financial snapshot (table)
    3. Bull/Bear debate
    4. Reviewer conclusion
    """
    ed = wm.extracted_data
    meta = wm.report_meta
    core = ed.core
    kr = ed.key_ratios

    lines = []

    # ---- Header ----
    lines.append(f"# {ed.company_name}（{ed.stock_code}）{ed.fiscal_year}年年报 多Agent分析报告")
    lines.append("")
    lines.append(f"> 分析时间：{datetime.now().strftime('%Y-%m-%d %H:%M')} "
                 f"| 数据来源：{'新浪财经(akshare)' if meta.data_source == 'akshare' else 'PDF提取'} "
                 f"| 分析耗时：{wm.elapsed_seconds:.1f}s")
    lines.append("")

    # ---- Section 1: Core Financial Snapshot ----
    lines.append("---")
    lines.append("")
    lines.append("## 一、核心财务速览")
    lines.append("")

    # Build financial table — find previous year from history, not just [-2]
    target_year = int(ed.fiscal_year)
    prev_year_str = str(target_year - 1)
    prev_rev = next((d["value"] for d in ed.history_revenue if d["year"] == prev_year_str), None)
    prev_np = next((d["value"] for d in ed.history_net_profit if d["year"] == prev_year_str), None)

    lines.append(f"| 指标 | {ed.fiscal_year}年 | {prev_year_str}年 | 同比变化 | 行业均值 | 行业排名 |")
    lines.append("|------|--------|--------|----------|----------|----------|")

    # Revenue
    lines.append(_table_row("营业总收入", core.revenue, prev_rev, "亿元",
                            ed.industry_avg_gross_margin, _fmt_val(core.revenue)))

    # Net profit
    lines.append(_table_row("归母净利润", core.net_profit, prev_np, "亿元"))

    # Gross margin previous year
    prev_gm = next((d["value"] for d in ed.history_gross_margin if d["year"] == prev_year_str), None)
    prev_nm = next((d["value"] for d in ed.history_net_margin if d["year"] == prev_year_str), None)
    prev_roe = next((d["value"] for d in ed.history_roe if d["year"] == prev_year_str), None)
    prev_dr = next((d["value"] for d in ed.history_debt_ratio if d["year"] == prev_year_str), None)
    # Use `is not None` instead of `or` — 0.0 is a valid financial value (e.g. zero ROE)
    def _first_of(*vals):
        for v in vals:
            if v is not None:
                return v
        return None

    pct_fields = [
        ("毛利率", _first_of(core.gross_margin, kr.gross_margin if kr else None), prev_gm, ed.industry_avg_gross_margin),
        ("净利率", _first_of(core.net_margin, kr.net_margin if kr else None), prev_nm, ed.industry_avg_net_margin),
        ("ROE", _first_of(core.roe, kr.roe if kr else None), prev_roe, ed.industry_avg_roe),
        ("资产负债率", _first_of(core.debt_ratio, kr.debt_ratio if kr else None), prev_dr, ed.industry_avg_debt_ratio),
    ]
    for name, val, prev, ind_avg in pct_fields:
        lines.append(_table_row_pct(name, val, prev, ind_avg))

    # Operating cash flow
    lines.append(_table_row("经营现金流", core.operating_cash_flow, None, "亿元"))

    # EPS
    lines.append(_table_row("EPS", core.eps, None, "元"))

    lines.append("")

    # Historical trend
    if ed.history_revenue:
        rev_trend = " → ".join(f"{d['value']:.0f}亿" for d in ed.history_revenue if d.get('value'))
        lines.append(f"**近{len(ed.history_revenue)}年营收趋势**：{rev_trend}")
        lines.append("")

    if ed.history_net_profit:
        np_trend = " → ".join(f"{d['value']:.0f}亿" for d in ed.history_net_profit if d.get('value'))
        lines.append(f"**近{len(ed.history_net_profit)}年净利趋势**：{np_trend}")
        lines.append("")

    # ---- Section 2: Debate ----
    lines.append("---")
    lines.append("")
    lines.append("## 二、多空辩论")
    lines.append("")

    # Bull view
    bull_view = wm.bull_view_r2 if wm.bull_view_r2 else wm.bull_view_r1
    if bull_view:
        lines.append(f"### Bull 看多观点（{bull_view.model}）")
        lines.append("")
        lines.append(f"**整体判断：{bull_view.overall_sentiment}**")
        lines.append("")
        for a in bull_view.arguments:
            lines.append(f"{a.index}. **{a.claim}**")
            lines.append(f"   - {a.evidence}")
            lines.append(f"   - 来源：`{'`, `'.join(a.source_field)}` | 置信度：{a.confidence:.0%}")
            lines.append("")

    # Bear view
    bear_view = wm.bear_view_r2 if wm.bear_view_r2 else wm.bear_view_r1
    if bear_view:
        lines.append(f"### Bear 看空观点（{bear_view.model}）")
        lines.append("")
        lines.append(f"**整体判断：{bear_view.overall_sentiment}**")
        lines.append("")
        for a in bear_view.arguments:
            lines.append(f"{a.index}. **{a.claim}**")
            lines.append(f"   - {a.evidence}")
            refute = f" | 反驳Bull论点#{a.refutes_bull_argument_index}" if a.refutes_bull_argument_index else ""
            lines.append(f"   - 来源：`{'`, `'.join(a.source_field)}` | 置信度：{a.confidence:.0%}{refute}")
            lines.append("")

    # ---- Section 3: Reviewer Conclusion ----
    lines.append("---")
    lines.append("")

    rj = wm.reviewer_judgment
    lines.append(f"## 三、仲裁结论（Reviewer / {rj.model if rj else 'N/A'}）")
    lines.append("")

    if rj:
        lines.append(f"### 综合判断：**{rj.overall_sentiment}（置信度 {rj.confidence:.0%}）**")
        lines.append("")

        if rj.verified_arguments:
            lines.append("**验证通过的论点：**")
            lines.append("")
            for v in rj.verified_arguments:
                if isinstance(v, dict):
                    lines.append(f"- {v.get('agent', '?')}#{v.get('argument_index', '?')}: {v.get('claim', v.get('verification_note', ''))}")
                elif isinstance(v, int):
                    lines.append(f"- 论点#{v}")
            lines.append("")

        if rj.rejected_arguments:
            lines.append("**驳回的论点：**")
            lines.append("")
            for r in rj.rejected_arguments:
                if isinstance(r, dict):
                    lines.append(f"- {r.get('agent', '?')}#{r.get('argument_index', '?')}: "
                                 f"{r.get('rejection_reason', r.get('claim', ''))}")
            lines.append("")

        if rj.risk_flags:
            lines.append("**风险标记：**")
            lines.append("")
            for flag in rj.risk_flags:
                lines.append(f"- {flag}")
            lines.append("")

        if rj.core_insight:
            lines.append(f"**核心洞察：**{rj.core_insight}")
            lines.append("")

    lines.append("---")
    lines.append(f"\n*报告由 A股财报多Agent分析系统 自动生成 | 总 Token 消耗: {wm.total_tokens}*")

    return "\n".join(lines)


# ---- Helper functions ----

def _fmt(value: Optional[float], unit: str = "") -> str:
    """Format a value for display."""
    if value is None:
        return "N/A"
    if unit == "亿元" and abs(value) >= 0.01:
        return f"{value:,.2f}亿"
    if unit == "元":
        return f"{value:.2f}元"
    return f"{value:.2f}"


def _fmt_pct(value: Optional[float]) -> str:
    """Format a ratio as percentage."""
    if value is None:
        return "N/A"
    return f"{value * 100:.1f}%"


def _fmt_val(value: Optional[float]) -> str:
    """Best-effort formatting."""
    if value is None:
        return "N/A"
    if abs(value) >= 100:
        return f"{value:,.0f}亿"
    if abs(value) >= 1:
        return f"{value:.2f}亿"
    return f"{value:.4f}"


def _yoy_change(current: Optional[float], previous: Optional[float]) -> str:
    """Format YoY change with bold for significant changes."""
    if current is None or previous is None or previous == 0:
        return "—"
    change = (current - previous) / abs(previous)
    sign = "+" if change >= 0 else ""
    pct = f"{sign}{change * 100:.1f}%"
    if abs(change) >= 0.1:
        return f"**{pct}**"
    return pct


def _table_row(name: str, current: Optional[float], previous: Optional[float],
               unit: str, ind_avg: Optional[float] = None, rank: str = "") -> str:
    """Build a table row."""
    cur_str = _fmt(current, unit)
    prev_str = _fmt(previous, unit) if previous is not None else "—"
    yoy = _yoy_change(current, previous)
    ind_str = _fmt(ind_avg, unit) if ind_avg is not None else "—"
    return f"| {name} | {cur_str} | {prev_str} | {yoy} | {ind_str} | — |"


def _table_row_pct(name: str, current: Optional[float], previous: Optional[float],
                    ind_avg: Optional[float]) -> str:
    """Build a table row for percentage fields."""
    cur_str = _fmt_pct(current)
    prev_str = _fmt_pct(previous) if previous is not None else "—"
    yoy = _yoy_change(current, previous) if previous is not None else "—"
    # For pct fields YoY is in percentage points
    if current is not None and previous is not None:
        pp = (current - previous) * 100
        sign = "+" if pp >= 0 else ""
        yoy = f"{sign}{pp:.1f}pp"
    ind_str = _fmt_pct(ind_avg) if ind_avg is not None else "—"
    return f"| {name} | {cur_str} | {prev_str} | {yoy} | {ind_str} | — |"
