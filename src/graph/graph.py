"""
LangGraph orchestration graph — main pipeline.

Graph flow:
  START -> fetch_node -> bull_r1 -> bear_r1
        -> conditional_edge(should_rebut?)
            ├─ True -> bull_r2 -> bear_r2 -> reviewer
            └─ False -> reviewer (skip)
        -> checklist -> output_node -> END
"""
from __future__ import annotations

import json
import os
import time
from typing import Literal, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from src.data_fetcher.akshare_fetcher import fetch_all
from src.graph.agents import (
    _emit,
    _extract_json,
    create_llm_a,
    create_llm_b,
    run_bear_subgraph,
    run_bull_subgraph,
    run_reviewer_subgraph,
)
from src.graph.state import AgentState
from src.models.working_memory import (
    CoreFinancials,
    ExtractedData,
    WorkingMemory,
)
from src.output.report_generator import render_markdown_report
from src.prompts.extractor import EXTRACTOR_SYSTEM_PROMPT, EXTRACTOR_USER_TEMPLATE
from src.utils.pdf_parser import parse_pdf
from src.utils.tracer import tracer


# ── Graph node functions ──────────────────────────────────────────────────

def _fetch_node(state: AgentState) -> dict:
    """Stage 0: Fetch financial data from akshare or PDF."""
    _emit("stage_start", stage="fetch")
    wm = state["wm"]
    stock_code = state.get("stock_code", "")
    pdf_path = state.get("pdf_path")
    year = state.get("year")

    wm.stage = "FETCH"

    with tracer.trace_step("fetch"):
        if stock_code:
            wm = fetch_all(stock_code, year=year)
        elif pdf_path:
            wm = _extract_from_pdf(wm, pdf_path)
        else:
            wm.errors.append("必须提供 --stock 或 --pdf 参数")
            wm.stage = "ERROR"

    errors = list(wm.errors)
    if errors:
        _emit("error", stage="fetch", message="; ".join(errors))
        return {"wm": wm, "stage": "ERROR", "errors": errors}

    print(f"[LangGraph] Stage 0 done: data fetched for {wm.extracted_data.company_name}")
    _emit("stage_end", stage="fetch")
    return {"wm": wm, "stage": "FETCH"}


def _extract_from_pdf(wm: WorkingMemory, pdf_path: str) -> WorkingMemory:
    """Extract financial data from PDF using LLM (Provider A, T=0.0)."""
    text = parse_pdf(pdf_path)
    wm.report_meta.stock_code = "PDF"

    max_chars = 30000
    if len(text) > max_chars:
        print(f"[LangGraph] 警告: PDF 文本过长 ({len(text)} 字符)，截断至 {max_chars} 字符")
    text = text[:max_chars]

    user_message = EXTRACTOR_USER_TEMPLATE.format(text=text)

    llm = create_llm_a()
    llm.temperature = 0.0
    model_override = os.getenv("EXTRACTOR_MODEL", "")
    if model_override:
        llm.model_name = model_override

    response = llm.invoke([
        SystemMessage(content=EXTRACTOR_SYSTEM_PROMPT),
        HumanMessage(content=user_message),
    ])

    # Token counting from langchain response
    usage = response.response_metadata.get("token_usage", {})
    wm.total_tokens += usage.get("total_tokens", 0)

    data = _extract_json(response.content)

    core = CoreFinancials(
        revenue=data.get("revenue"),
        revenue_yoy=data.get("revenue_yoy"),
        net_profit=data.get("net_profit"),
        net_profit_yoy=data.get("net_profit_yoy"),
        gross_margin=data.get("gross_margin"),
        net_margin=data.get("net_margin"),
        roe=data.get("roe"),
        debt_ratio=data.get("debt_ratio"),
        operating_cash_flow=data.get("operating_cash_flow"),
        eps=data.get("eps"),
        current_ratio=data.get("current_ratio"),
        pe_ratio=data.get("pe_ratio"),
    )

    ed = ExtractedData(
        company_name=data.get("company_name", ""),
        stock_code=wm.report_meta.stock_code,
        fiscal_year=data.get("fiscal_year", ""),
        core=core,
    )

    wm.report_meta.company_name = ed.company_name
    wm.report_meta.data_source = "pdf"
    wm.extracted_data = ed
    wm.stage = "EXTRACT_DONE"

    return wm


def _bull_r1_node(state: AgentState) -> dict:
    """Stage 1a: Bull agent round 1 (Provider A)."""
    _emit("stage_start", stage="bull_r1")
    wm = state["wm"]
    wm.stage = "DEBATE_R1"
    print("[LangGraph] Stage 1a: Bull Agent...")

    with tracer.trace_step("bull_r1"):
        llm_a = create_llm_a()
        model_override = os.getenv("BULL_MODEL", "")
        if model_override:
            llm_a.model_name = model_override

        view, tokens = run_bull_subgraph(llm_a, wm, is_round_2=False)
        wm.bull_view_r1 = view
        wm.total_tokens += tokens

    _emit("stage_end", stage="bull_r1")
    return {"wm": wm}


def _bear_r1_node(state: AgentState) -> dict:
    """Stage 1b: Bear agent round 1 (Provider B)."""
    _emit("stage_start", stage="bear_r1")
    wm = state["wm"]
    print("[LangGraph] Stage 1b: Bear Agent...")

    with tracer.trace_step("bear_r1"):
        llm_b = create_llm_b()
        model_override = os.getenv("BEAR_MODEL", "")
        if model_override:
            llm_b.model_name = model_override

        view, tokens = run_bear_subgraph(llm_b, wm, is_round_2=False)
        wm.bear_view_r1 = view
        wm.total_tokens += tokens

    _emit("stage_end", stage="bear_r1")
    return {"wm": wm}


def _check_rebut(state: AgentState) -> Literal["rebut", "skip"]:
    """Conditional edge: decide whether to trigger debate round 2."""
    wm = state["wm"]
    if _should_rebut(wm):
        return "rebut"
    return "skip"


def _bull_r2_node(state: AgentState) -> dict:
    """Stage 2a: Bull rebuttal round 2 (Provider A)."""
    _emit("stage_start", stage="bull_r2")
    wm = state["wm"]
    wm.stage = "DEBATE_R2"
    print("[LangGraph] Stage 2a: Bull Rebuttal...")

    with tracer.trace_step("bull_r2"):
        llm_a = create_llm_a()
        model_override = os.getenv("BULL_MODEL", "")
        if model_override:
            llm_a.model_name = model_override

        view, tokens = run_bull_subgraph(llm_a, wm, is_round_2=True)
        wm.bull_view_r2 = view
        wm.total_tokens += tokens

    _emit("stage_end", stage="bull_r2")
    return {"wm": wm}


def _bear_r2_node(state: AgentState) -> dict:
    """Stage 2b: Bear rebuttal round 2 (Provider B)."""
    _emit("stage_start", stage="bear_r2")
    wm = state["wm"]
    print("[LangGraph] Stage 2b: Bear Rebuttal...")

    with tracer.trace_step("bear_r2"):
        llm_b = create_llm_b()
        model_override = os.getenv("BEAR_MODEL", "")
        if model_override:
            llm_b.model_name = model_override

        view, tokens = run_bear_subgraph(llm_b, wm, is_round_2=True)
        wm.bear_view_r2 = view
        wm.total_tokens += tokens

    _emit("stage_end", stage="bear_r2")
    return {"wm": wm}


def _reviewer_node(state: AgentState) -> dict:
    """Stage 3: Reviewer arbitration (Provider B, T=0.1)."""
    _emit("stage_start", stage="reviewer")
    wm = state["wm"]
    wm.stage = "REVIEW"
    print("[LangGraph] Stage 3: Reviewer...")

    with tracer.trace_step("reviewer"):
        llm_b = create_llm_b()
        llm_b.temperature = 0.1
        model_override = os.getenv("REVIEWER_MODEL", "")
        if model_override:
            llm_b.model_name = model_override

        judgment, tokens = run_reviewer_subgraph(llm_b, wm)
        wm.reviewer_judgment = judgment
        wm.total_tokens += tokens
        wm.stage = "REVIEW_DONE"

    _emit("stage_end", stage="reviewer")
    return {"wm": wm}


def _checklist_node(state: AgentState) -> dict:
    """
    Stage 3.5: Rule-based quality checklist (NO LLM).

    Checks data integrity and argument quality with hard rules.
    Demonstrates that not everything needs an LLM — deterministic
    validation is cheaper and more reliable.
    """
    _emit("stage_start", stage="checklist")
    wm = state["wm"]
    warnings = []

    with tracer.trace_step("checklist"):
        # --- Argument completeness checks ---
        all_bull = (wm.bull_view_r2 or wm.bull_view_r1)
        all_bear = (wm.bear_view_r2 or wm.bear_view_r1)

        if all_bull:
            bull_args = all_bull.arguments
            # Check 1: every argument has source_field
            missing_src = [a.index for a in bull_args if not a.source_field]
            if missing_src:
                warnings.append(f"Bull论点#{missing_src}缺少source_field，可能为幻觉")

            # Check 2: argument count
            if len(bull_args) < 3:
                warnings.append(f"Bull仅输出{len(bull_args)}条论点，不足要求的3条")
            if len(bull_args) > 5:
                warnings.append(f"Bull输出{len(bull_args)}条论点，超出建议的5条上限")

        if all_bear:
            bear_args = all_bear.arguments
            missing_src = [a.index for a in bear_args if not a.source_field]
            if missing_src:
                warnings.append(f"Bear论点#{missing_src}缺少source_field，可能为幻觉")

            if len(bear_args) < 3:
                warnings.append(f"Bear仅输出{len(bear_args)}条论点，不足要求的3条")

            # Check 3: at least 50% of Bear args should refute Bull
            if all_bull:
                refutations = sum(1 for a in bear_args if a.refutes_bull_argument_index is not None)
                ref_rate = refutations / len(all_bull.arguments)
                if ref_rate < 0.5:
                    warnings.append(f"Bear反驳率仅{ref_rate:.0%}，不足要求的50%")

        # --- Data sanity checks ---
        core = wm.extracted_data.core
        if core.gross_margin is not None and core.gross_margin < 0:
            warnings.append(f"毛利率为负({core.gross_margin:.1%})，需关注")
        if core.debt_ratio is not None and core.debt_ratio > 0.8:
            warnings.append(f"资产负债率超80%({core.debt_ratio:.1%})，高风险")
        if core.net_profit is not None and core.revenue is not None:
            if core.net_profit > core.revenue:
                warnings.append("净利润超过营收，数据可能异常")

        # --- Reviewer confidence check ---
        if wm.reviewer_judgment and wm.reviewer_judgment.confidence < 0.5:
            warnings.append(
                f"仲裁置信度仅{wm.reviewer_judgment.confidence:.0%}<50%，结论可信度低"
            )

        wm.checklist_warnings = warnings

        if warnings:
            print(f"  [Checklist] {len(warnings)}个警告:")
            for w in warnings:
                print(f"    [WARN] {w}")
        else:
            print(f"  [Checklist] 全部通过")

    _emit("stage_end", stage="checklist")
    return {"wm": wm}


def _output_node(state: AgentState) -> dict:
    """Stage 4: Generate final Markdown report."""
    _emit("stage_start", stage="output")
    wm = state["wm"]
    wm.stage = "OUTPUT"

    with tracer.trace_step("output"):
        report = render_markdown_report(wm)
        print(f"[LangGraph] Done in {wm.elapsed_seconds:.1f}s, {wm.total_tokens} tokens used")

    _emit("stage_end", stage="output")
    return {"wm": wm, "report": report, "stage": "OUTPUT"}


def _skip_r2_node(state: AgentState) -> dict:
    """Skip node for when rebuttal is not needed."""
    print("[LangGraph] Stage 2 skipped (no rebuttal needed)")
    return {}


# ── Rebuttal decision ─────────────────────────────────────────────────────

def _should_rebut(wm: WorkingMemory) -> bool:
    """Trigger round 2 if Bear refuted < 50% of Bull arguments or confidence gap > 0.3."""
    if not wm.bull_view_r1 or not wm.bear_view_r1:
        return False

    bull_args = wm.bull_view_r1.arguments
    bear_args = wm.bear_view_r1.arguments

    if not bull_args or not bear_args:
        return False

    refutations = sum(1 for a in bear_args if a.refutes_bull_argument_index is not None)
    refutation_rate = refutations / len(bull_args)

    if refutation_rate < 0.5:
        print(f"  -> R2 triggered: refutation rate {refutation_rate:.0%} < 50%")
        return True

    bull_conf = sum(a.confidence for a in bull_args) / len(bull_args)
    bear_conf = sum(a.confidence for a in bear_args) / len(bear_args)
    if abs(bull_conf - bear_conf) > 0.3:
        print(f"  -> R2 triggered: confidence gap {abs(bull_conf - bear_conf):.2f}")
        return True

    return False


# ── Graph builder ─────────────────────────────────────────────────────────

def _build_graph():
    """Build the full LangGraph analysis pipeline."""
    graph = StateGraph(AgentState)

    graph.add_node("fetch", _fetch_node)
    graph.add_node("bull_r1", _bull_r1_node)
    graph.add_node("bear_r1", _bear_r1_node)
    graph.add_node("bull_r2", _bull_r2_node)
    graph.add_node("bear_r2", _bear_r2_node)
    graph.add_node("skip_r2", _skip_r2_node)
    graph.add_node("reviewer", _reviewer_node)
    graph.add_node("checklist", _checklist_node)
    graph.add_node("output", _output_node)

    graph.add_edge(START, "fetch")
    graph.add_edge("fetch", "bull_r1")
    graph.add_edge("bull_r1", "bear_r1")

    graph.add_conditional_edges("bear_r1", _check_rebut, {
        "rebut": "bull_r2",
        "skip": "skip_r2",
    })
    graph.add_edge("bull_r2", "bear_r2")
    graph.add_edge("bear_r2", "reviewer")
    graph.add_edge("skip_r2", "reviewer")

    graph.add_edge("reviewer", "checklist")
    graph.add_edge("checklist", "output")
    graph.add_edge("output", END)

    return graph.compile()


_compiled_graph = None


def _get_graph():
    global _compiled_graph
    if _compiled_graph is None:
        _compiled_graph = _build_graph()
    return _compiled_graph


# ── Analysis-only graph (no fetch) for interactive mode ─────────────────

def _build_analysis_graph():
    """Build a LangGraph pipeline that starts from bull_r1 (skips fetch)."""
    graph = StateGraph(AgentState)

    graph.add_node("bull_r1", _bull_r1_node)
    graph.add_node("bear_r1", _bear_r1_node)
    graph.add_node("bull_r2", _bull_r2_node)
    graph.add_node("bear_r2", _bear_r2_node)
    graph.add_node("skip_r2", _skip_r2_node)
    graph.add_node("reviewer", _reviewer_node)
    graph.add_node("checklist", _checklist_node)
    graph.add_node("output", _output_node)

    graph.add_edge(START, "bull_r1")
    graph.add_edge("bull_r1", "bear_r1")

    graph.add_conditional_edges("bear_r1", _check_rebut, {
        "rebut": "bull_r2",
        "skip": "skip_r2",
    })
    graph.add_edge("bull_r2", "bear_r2")
    graph.add_edge("bear_r2", "reviewer")
    graph.add_edge("skip_r2", "reviewer")

    graph.add_edge("reviewer", "checklist")
    graph.add_edge("checklist", "output")
    graph.add_edge("output", END)

    return graph.compile()


_compiled_analysis_graph = None


def _get_analysis_graph():
    global _compiled_analysis_graph
    if _compiled_analysis_graph is None:
        _compiled_analysis_graph = _build_analysis_graph()
    return _compiled_analysis_graph


# ── Public entry point ────────────────────────────────────────────────────

def analyze_with_langgraph(
    stock_code: Optional[str] = None,
    pdf_path: Optional[str] = None,
    year: Optional[str] = None,
) -> WorkingMemory:
    """
    Run the full analysis pipeline using LangGraph.

    Args:
        stock_code: A-share stock code (e.g., "600519")
        pdf_path: Path to PDF annual report
        year: Fiscal year (auto-detect latest if None)

    Returns:
        WorkingMemory with full analysis results
    """
    start_time = time.time()

    tracer.start_session(stock_code=stock_code or "PDF")

    # Validate providers via env vars or UI overrides
    from src.graph.agents import _llm_config_overrides
    def _has_provider(key: str) -> bool:
        return bool(
            os.getenv(f"LLM_{key}_API_KEY")
            or _llm_config_overrides.get(key, {}).get("api_key")
        )
    has_a = _has_provider("A")
    has_b = _has_provider("B")
    if not has_a and not has_b:
        raise RuntimeError("请先在 UI 侧边栏配置 Provider A/B 的 API Key，或在 .env 中设置 LLM_A_API_KEY 和 LLM_B_API_KEY。")
    if not has_a or not has_b:
        print(f"[LangGraph] WARNING: 只有 {'A' if has_a else 'B'} 个 provider 可用，部分 Agent 将不可用。")

    wm = WorkingMemory()

    initial_state: AgentState = {
        "stock_code": stock_code or "",
        "pdf_path": pdf_path,
        "year": year,
        "wm": wm,
        "messages": [],
        "stage": "INIT",
        "errors": [],
        "report": "",
    }

    graph = _get_graph()
    result = graph.invoke(initial_state)

    result_wm: WorkingMemory = result["wm"]
    result_wm.elapsed_seconds = time.time() - start_time

    return result_wm


def run_analysis_pipeline(wm: WorkingMemory) -> WorkingMemory:
    """
    Run the analysis pipeline (bull/bear debate + reviewer + output) on an
    already-fetched WorkingMemory.  Skips the data-fetch stage so it can be
    used in interactive mode where data was fetched upfront.

    Args:
        wm: WorkingMemory with extracted_data already populated.

    Returns:
        WorkingMemory with full analysis results.
    """
    start_time = time.time()

    tracer.start_session(stock_code=wm.extracted_data.stock_code or "interactive")

    initial_state: AgentState = {
        "stock_code": wm.extracted_data.stock_code or "",
        "pdf_path": None,
        "year": wm.extracted_data.fiscal_year,
        "wm": wm,
        "messages": [],
        "stage": "FETCH",
        "errors": [],
        "report": "",
    }

    graph = _get_analysis_graph()
    result = graph.invoke(initial_state)

    result_wm: WorkingMemory = result["wm"]
    result_wm.elapsed_seconds = time.time() - start_time

    return result_wm
