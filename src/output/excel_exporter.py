"""
Excel report exporter — v4.0.1 five-dimension analysis.
Uses openpyxl to generate a 5-sheet workbook for analysts.
"""
from __future__ import annotations

from src.models.working_memory import WorkingMemory

try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    HAS_OPENPYXL = True

    # Styling（必须在 try 内定义：openpyxl 缺失时不会在 import 阶段 NameError，
    # 之前的版本里样式在模块级裸引用 PatternFill，HAS_OPENPYXL 保护形同虚设）
    HEADER_FILL = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
    HEADER_FONT = Font(name="Arial", bold=True, color="FFFFFF", size=11)
    DATA_FONT = Font(name="Arial", size=10)
    PASS_FILL = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    FAIL_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
    THIN_BORDER = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin"),
    )
except ImportError:
    HAS_OPENPYXL = False
    HEADER_FILL = HEADER_FONT = DATA_FONT = PASS_FILL = FAIL_FILL = THIN_BORDER = None


def _num(v) -> float | None:
    """数值健壮性：LLM 可能输出字符串数字/None/非数字，统一转 float。"""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _sanitize_cell(v):
    """
    Excel 公式注入防护（CWE-1236）：以 = + - @ 开头的字符串会被 Excel
    当作公式执行。统一加前导单引号使其按纯文本处理。
    """
    if isinstance(v, str):
        s = v.lstrip()
        if s.startswith(("=", "+", "-", "@")):
            return "'" + v
    return v


def generate_excel_report(wm: WorkingMemory, output_path: str) -> str:
    """
    Generate a 5-sheet Excel workbook.
    Returns the output path on success.
    """
    if not HAS_OPENPYXL:
        raise ImportError("openpyxl is required for Excel export. Install: pip install openpyxl")

    wb = openpyxl.Workbook()

    _sheet_raw_data(wb, wm)
    _sheet_dimensions(wb, wm)
    _sheet_risks(wb, wm)
    _sheet_fact_check(wb, wm)
    _sheet_synthesis(wb, wm)

    # Remove default sheet if unused
    if "Sheet" in wb.sheetnames and len(wb.sheetnames) > 5:
        del wb["Sheet"]

    wb.save(output_path)
    return output_path


def _write_header(ws, row: int, headers: list[str]):
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=row, column=col, value=_sanitize_cell(h))
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center")
        cell.border = THIN_BORDER


def _write_row(ws, row: int, values: list, bold: bool = False):
    for col, v in enumerate(values, 1):
        cell = ws.cell(row=row, column=col, value=_sanitize_cell(v))
        cell.font = Font(name="Arial", size=10, bold=bold)
        cell.border = THIN_BORDER
        cell.alignment = Alignment(horizontal="center" if col > 1 else "left")


def _auto_width(ws):
    for col_cells in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col_cells[0].column)
        for cell in col_cells:
            if cell.value:
                max_len = max(max_len, len(str(cell.value)))
        ws.column_dimensions[col_letter].width = min(max_len + 4, 50)


# ── Sheet 1: Raw Data ──────────────────────────────────────────────────────

def _sheet_raw_data(wb, wm: WorkingMemory):
    ws = wb.active
    ws.title = "原始数据"
    ed = wm.extracted_data
    core = ed.core

    headers = ["指标", "当前值", "单位"]
    _write_header(ws, 1, headers)

    fields = [
        ("公司名称", ed.company_name, ""),
        ("股票代码", ed.stock_code, ""),
        ("财年", ed.fiscal_year, ""),
        ("行业", ed.industry_name, ""),
    ]
    core_fields = [
        ("营业总收入", core.revenue, "亿元"),
        ("营收同比增速", core.revenue_yoy, "%"),
        ("归母净利润", core.net_profit, "亿元"),
        ("净利同比增速", core.net_profit_yoy, "%"),
        ("毛利率", core.gross_margin, "%"),
        ("净利率", core.net_margin, "%"),
        ("ROE", core.roe, "%"),
        ("资产负债率", core.debt_ratio, "%"),
        ("经营现金流", core.operating_cash_flow, "亿元"),
        ("EPS", core.eps, "元"),
        ("流动比率", core.current_ratio, ""),
        ("市盈率(PE)", core.pe_ratio, ""),
    ]

    row = 2
    all_fields = fields + core_fields
    for name, val, unit in all_fields:
        num = _num(val)
        if num is not None and unit == "%":
            formatted = f"{num * 100:.1f}%"
        elif num is not None and unit == "亿元":
            formatted = f"{num:.2f}"
        elif num is None:
            formatted = "N/A"
        else:
            formatted = val
        _write_row(ws, row, [name, formatted, unit])
        row += 1

    _auto_width(ws)


# ── Sheet 2: Dimension Analysis ────────────────────────────────────────────

def _sheet_dimensions(wb, wm: WorkingMemory):
    ws = wb.create_sheet("五维分析")

    _write_header(ws, 1, ["维度", "情绪", "置信度", "总结", "关键发现", "风险标记"])

    row = 2
    for dim_name in ["growth", "profitability", "financial_health",
                      "operational_efficiency", "valuation"]:
        da = wm.dimension_results.get(dim_name)
        if not da:
            _write_row(ws, row, [dim_name, "N/A", "N/A", "数据不足", "", ""])
            row += 1
            continue

        sentiment_label = {"positive": "向好", "negative": "承压", "neutral": "中性"}
        confidence = _num(da.confidence) or 0.0
        _write_row(ws, row, [
            dim_name,
            sentiment_label.get(da.sentiment, str(da.sentiment or "?")),
            f"{confidence:.0%}",
            da.summary or "",
            "\n".join(f"- {f}" for f in (da.key_findings or [])),
            "\n".join(f"- {r}" for r in (da.risk_flags or [])) if da.risk_flags else "无",
        ])
        row += 1

    _auto_width(ws)


# ── Sheet 3: Risk Registry ─────────────────────────────────────────────────

def _sheet_risks(wb, wm: WorkingMemory):
    ws = wb.create_sheet("风险清单")

    _write_header(ws, 1, ["严重度", "风险描述", "来源维度"])

    synthesis = wm.dimension_results.get("_synthesis", {})
    row = 2

    if synthesis and synthesis.get("ranked_risks"):
        for r in synthesis["ranked_risks"]:
            _write_row(ws, row, [
                r.get("severity", "?"),
                r.get("risk", ""),
                r.get("source_dimension", ""),
            ])
            row += 1
    else:
        # Fallback: aggregate from dimension risk_flags
        for dim_name, da in wm.dimension_results.items():
            if dim_name.startswith("_"):
                continue
            for risk in da.risk_flags:
                _write_row(ws, row, ["-", risk, dim_name])
                row += 1

    _auto_width(ws)


# ── Sheet 4: Fact Check ────────────────────────────────────────────────────

def _sheet_fact_check(wb, wm: WorkingMemory):
    ws = wb.create_sheet("事实核验")

    _write_header(ws, 1, ["状态", "字段路径", "声称值", "实际值", "偏差", "维度"])

    fc = wm.fact_check
    row = 2

    if fc and fc.claims:
        for c in fc.claims:
            status_icon = {"verified": "✓", "mismatch": "✗", "unverifiable": "?"}.get(c.status, "?")
            rel_err_num = _num(c.relative_error)
            rel_err = f"{rel_err_num:.1%}" if rel_err_num is not None else "—"
            actual_num = _num(c.actual_value)
            actual_str = f"{actual_num}" if actual_num is not None else "N/A"
            _write_row(ws, row, [
                f"{status_icon} {c.status}",
                c.field_path,
                c.claimed_value,
                actual_str,
                rel_err,
                c.dimension,
            ])
            # Color code
            if c.status == "verified":
                for col in range(1, 7):
                    ws.cell(row=row, column=col).fill = PASS_FILL
            elif c.status == "mismatch":
                for col in range(1, 7):
                    ws.cell(row=row, column=col).fill = FAIL_FILL
            row += 1

        # Summary row
        row += 1
        _write_row(ws, row, [
            f"准确率: {fc.accuracy_pct:.0%}",
            f"通过: {fc.verified_count}/{fc.total_claims}",
            f"偏差: {fc.mismatch_count}",
            f"无法验证: {fc.unverifiable_count}",
            "", ""
        ], bold=True)

    audit = wm.metadata.narrative_audit
    if audit:
        _write_row(ws, row+2, ["正文规则检查", audit["checked"], "数值一致", audit["consistent"],
                               "隐藏条目", audit["withheld"]])
        _write_header(ws, row+3, ["位置", "指标", "结果", "来源类型"])
        for i, check in enumerate(audit["checks"], row+4):
            _write_row(ws, i, [check["path"], check["field"], check["result"], check["source"]])
        if repairs := audit.get("repairs"):
            cursor = row+5+len(audit["checks"])
            _write_header(ws, cursor, ["局部修复位置", "保留事实", "公式", "输入值（亿元）"])
            for entry in repairs:
                for fact in entry["facts"]:
                    cursor += 1
                    operands = ", ".join(f"{x['field']}@{x['year']}={x['value']}" for x in fact["inputs"])
                    _write_row(ws, cursor, [entry["path"],fact["statement"],fact["formula"],operands])
    _auto_width(ws)


# ── Sheet 5: Synthesis ─────────────────────────────────────────────────────

def _sheet_synthesis(wb, wm: WorkingMemory):
    ws = wb.create_sheet("综合结论")

    synthesis = wm.dimension_results.get("_synthesis", {})

    _write_header(ws, 1, ["项目", "内容"])
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 80

    items = [
        ("整体判断", synthesis.get("overall_sentiment", "N/A")),
        ("置信度", f"{_num(synthesis.get('overall_confidence')) or 0:.0%}"),
        ("一句话总结", synthesis.get("one_line_summary", "N/A")),
        ("核心洞察", synthesis.get("core_insight", "N/A")),
        ("事实核验评价", synthesis.get("fact_check_note", "N/A")),
        ("主要优势", "\n".join(f"- {s}" for s in synthesis.get("key_strengths", []))),
        ("主要劣势", "\n".join(f"- {w}" for w in synthesis.get("key_weaknesses", []))),
    ]

    for row_idx, (label, content) in enumerate(items, 2):
        _write_row(ws, row_idx, [label, content])
        ws.cell(row=row_idx, column=1).font = Font(name="Arial", size=10, bold=True)
