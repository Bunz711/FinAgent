"""
Markdown Report Generator — v4.0.1 five-dimension analysis report.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from src.models.working_memory import KeyRatios, WorkingMemory


DIM_LABELS = {
    "growth": "成长性", "profitability": "盈利能力",
    "financial_health": "财务健康", "operational_efficiency": "运营效率",
    "valuation": "估值分析",
}


def render_markdown_report(wm: WorkingMemory) -> str:
    """Generate a structured Markdown report from WorkingMemory."""
    ed = wm.extracted_data
    meta = wm.report_meta
    core = ed.core
    kr = ed.key_ratios

    lines = []

    # ---- Header ----
    lines.append(f"# {ed.company_name or ''}（{ed.stock_code or ''}）{ed.fiscal_year or ''}年年报 分析报告")
    lines.append("")
    dq = wm.data_quality
    dq_note = ""
    if dq:
        dq_note = (f" | 数据完整度: {dq.completeness_pct:.0%}"
                   f"（{dq.core_fields_fetched}/{dq.core_fields_total}）")
    meta_info = wm.metadata
    fc_acc = f" | 事实核验准确率: {meta_info.fact_check_accuracy:.0%}" if meta_info.fact_check_accuracy > 0 else ""
    lines.append(
        f"> 分析时间：{datetime.now().strftime('%Y-%m-%d %H:%M')} "
        f"| 数据来源：{'akshare' if meta.data_source == 'akshare' else 'PDF提取'}"
        f" | 模型: {meta_info.model_a} / {meta_info.model_b}"
        f" | 耗时：{wm.elapsed_seconds:.1f}s{dq_note}{fc_acc}"
    )
    lines.append(f"> Run ID: {meta_info.run_id}")
    lines.append("")

    # ---- Section 1: Core Financial Snapshot ----
    _build_financial_snapshot(lines, wm)

    # ---- Section 2: Five-Dimension Analysis ----
    _build_dimension_section(lines, wm)

    # ---- Section 3: Fact Check ----
    _build_fact_check_section(lines, wm)

    # ---- Section 4: Synthesis ----
    _build_synthesis_section(lines, wm)

    lines.append("---")
    total_tokens = meta_info.total_tokens or wm.total_tokens
    lines.append(f"\n*报告由 FinAgent v4.0.1 自动生成 | 总 Token 消耗: {total_tokens}*")

    return "\n".join(lines)


def _build_financial_snapshot(lines: list[str], wm: WorkingMemory):
    """Section 1: Core financial table."""
    ed = wm.extracted_data
    core = ed.core
    kr = ed.key_ratios
    try:
        target_year = int(ed.fiscal_year)
    except (ValueError, TypeError):
        target_year = 0
    prev_year_str = str(target_year - 1) if target_year > 0 else ""

    prev_rev = _prev_val(ed.history_revenue, prev_year_str)
    prev_np = _prev_val(ed.history_net_profit, prev_year_str)
    prev_gm = _prev_val(ed.history_gross_margin, prev_year_str)
    prev_nm = _prev_val(ed.history_net_margin, prev_year_str)
    prev_roe = _prev_val(ed.history_roe, prev_year_str)
    prev_dr = _prev_val(ed.history_debt_ratio, prev_year_str)

    def _co(*vals):
        for v in vals:
            if v is not None:
                return v
        return None

    lines.append("---")
    lines.append("")
    lines.append("## 一、核心财务速览")
    lines.append("")

    lines.append(f"| 指标 | {ed.fiscal_year}年 | {prev_year_str}年 | 同比变化 | 行业均值 |")
    lines.append("|------|--------|--------|----------|----------|")

    lines.append(_table_row("营业总收入", core.revenue, prev_rev, "亿元"))
    lines.append(_table_row("归母净利润", core.net_profit, prev_np, "亿元"))

    pct_fields = [
        ("毛利率", _co(core.gross_margin, kr.gross_margin if kr else None), prev_gm,
         ed.industry_avg_gross_margin),
        ("净利率", _co(core.net_margin, kr.net_margin if kr else None), prev_nm,
         ed.industry_avg_net_margin),
        ("ROE", _co(core.roe, kr.roe if kr else None), prev_roe,
         ed.industry_avg_roe),
        ("资产负债率", _co(core.debt_ratio, kr.debt_ratio if kr else None), prev_dr,
         ed.industry_avg_debt_ratio),
    ]
    for name, val, prev, ind_avg in pct_fields:
        lines.append(_table_row_pct(name, val, prev, ind_avg))

    lines.append(_table_row("经营现金流", core.operating_cash_flow, None, "亿元"))
    lines.append(_table_row("EPS", core.eps, None, "元"))
    lines.append("")

    # Trend lines
    if ed.history_revenue:
        trend = " → ".join(
            f"{v:.0f}亿" for d in ed.history_revenue
            if (v := _num(d.get("value"))) is not None)
        lines.append(f"**近{len(ed.history_revenue)}年营收趋势**：{trend}")
        lines.append("")
    if ed.history_net_profit:
        trend = " → ".join(
            f"{v:.0f}亿" for d in ed.history_net_profit
            if (v := _num(d.get("value"))) is not None)
        lines.append(f"**近{len(ed.history_net_profit)}年净利趋势**：{trend}")
        lines.append("")


def _build_dimension_section(lines: list[str], wm: WorkingMemory):
    """Section 2: Five-dimension analysis."""
    lines.append("---")
    lines.append("")
    lines.append("## 二、五维度分析")
    lines.append("")

    for dim_name in ["growth", "profitability", "financial_health",
                      "operational_efficiency", "valuation"]:
        da = wm.dimension_results.get(dim_name)
        label = DIM_LABELS.get(dim_name, dim_name)
        if not da:
            lines.append(f"### {label}")
            lines.append("")
            lines.append("数据不足，未完成此维度分析。")
            lines.append("")
            continue

        icon = {"positive": "↑", "negative": "↓", "neutral": "→"}.get(da.sentiment, "→")
        confidence = _num(da.confidence) or 0.0
        lines.append(f"### {label} {icon}（置信度 {confidence:.0%}）")
        lines.append("")
        lines.append(f"**总结**: {da.summary}")
        lines.append("")
        lines.append("**关键发现**:")
        for f in da.key_findings:
            lines.append(f"- {f}")
        lines.append("")
        if da.risk_flags:
            lines.append("**风险标记**:")
            for r in da.risk_flags:
                lines.append(f"- ⚠ {r}")
            lines.append("")


def _build_fact_check_section(lines: list[str], wm: WorkingMemory):
    """Section 3: Fact-check results."""
    lines.append("---")
    lines.append("")
    lines.append("## 三、数字事实核验")
    lines.append("")

    fc = wm.fact_check
    if not fc or fc.total_claims == 0:
        lines.append("未执行事实核验。")
        lines.append("")
        return

    lines.append(
        f"共核验 **{fc.total_claims}** 项数字声称 | "
        f"✓ 通过 {fc.verified_count} | "
        f"✗ 偏差 {fc.mismatch_count} | "
        f"? 无法验证 {fc.unverifiable_count} | "
        f"准确率 **{fc.accuracy_pct:.0%}**"
    )
    lines.append("")

    if fc.claims:
        for c in fc.claims:
            icon = "✓" if c.status == "verified" else "✗" if c.status == "mismatch" else "?"
            actual_str = _fmt(c.actual_value, "") if c.actual_value is not None else "N/A"
            lines.append(
                f"- {icon} `{c.field_path}`: "
                f"声称 {c.claimed_value} vs 实际 {actual_str}"
            )
        lines.append("")


def _build_synthesis_section(lines: list[str], wm: WorkingMemory):
    """Section 4: Synthesis."""
    lines.append("---")
    lines.append("")
    lines.append("## 四、综合评估")
    lines.append("")

    synthesis = wm.dimension_results.get("_synthesis", {})  # type: ignore
    if not synthesis:
        lines.append("未生成综合评估。")
        lines.append("")
        return

    overall = synthesis.get("overall_sentiment", "N/A")
    conf = _num(synthesis.get("overall_confidence")) or 0
    lines.append(f"**整体判断**: {overall}（置信度 {conf:.0%}）")
    lines.append("")
    lines.append(f"**一句话总结**: {synthesis.get('one_line_summary', 'N/A')}")
    lines.append("")
    lines.append(f"**核心洞察**: {synthesis.get('core_insight', 'N/A')}")
    lines.append("")

    if synthesis.get("ranked_risks"):
        lines.append("**风险排序**:")
        for r in synthesis["ranked_risks"]:
            lines.append(f"  {r.get('rank', '?')}. [{r.get('severity', '?')}] {r.get('risk', '')} "
                         f"（来源: {r.get('source_dimension', '?')}）")
        lines.append("")

    if synthesis.get("key_strengths"):
        lines.append("**主要优势**:")
        for s in synthesis["key_strengths"]:
            lines.append(f"- {s}")
        lines.append("")

    if synthesis.get("key_weaknesses"):
        lines.append("**主要劣势**:")
        for w in synthesis["key_weaknesses"]:
            lines.append(f"- {w}")
        lines.append("")

    if synthesis.get("fact_check_note"):
        lines.append(f"**事实核验评价**: {synthesis['fact_check_note']}")
        lines.append("")


# ── Helpers ─────────────────────────────────────────────────────────────────

def _num(v) -> Optional[float]:
    """数值健壮性：LLM 输出可能是字符串数字/None/非数字，统一转 float。"""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _prev_val(history: list[dict], year_str: str) -> Optional[float]:
    for d in history:
        if d.get("year") == year_str:
            return _num(d.get("value"))
    return None


def _fmt(value: Optional[float], unit: str = "") -> str:
    num = _num(value)
    if num is None:
        return "N/A"
    if unit == "亿元" and abs(num) >= 0.01:
        return f"{num:,.2f}亿"
    if unit == "元":
        return f"{num:.2f}元"
    return f"{num:.2f}"


def _fmt_pct(value: Optional[float]) -> str:
    num = _num(value)
    if num is None:
        return "N/A"
    return f"{num * 100:.1f}%"


def _yoy_change(current: Optional[float], previous: Optional[float]) -> str:
    cur = _num(current)
    prev = _num(previous)
    if cur is None or prev is None or prev == 0:
        return "—"
    change = (cur - prev) / abs(prev)
    sign = "+" if change >= 0 else ""
    pct = f"{sign}{change * 100:.1f}%"
    return f"**{pct}**" if abs(change) >= 0.1 else pct


def _table_row(name: str, current: Optional[float], previous: Optional[float],
               unit: str) -> str:
    cur_str = _fmt(current, unit)
    prev_str = _fmt(previous, unit) if previous is not None else "—"
    yoy = _yoy_change(current, previous)
    return f"| {name} | {cur_str} | {prev_str} | {yoy} | — |"


def _table_row_pct(name: str, current: Optional[float], previous: Optional[float],
                    ind_avg: Optional[float]) -> str:
    cur_num = _num(current)
    prev_num = _num(previous)
    ind_num = _num(ind_avg)
    cur_str = _fmt_pct(cur_num)
    prev_str = _fmt_pct(prev_num) if prev_num is not None else "—"
    yoy = "—"
    if cur_num is not None and prev_num is not None:
        pp = (cur_num - prev_num) * 100
        sign = "+" if pp >= 0 else ""
        yoy = f"{sign}{pp:.1f}pp"
    ind_str = _fmt_pct(ind_num) if ind_num is not None else "—"
    return f"| {name} | {cur_str} | {prev_str} | {yoy} | {ind_str} |"
