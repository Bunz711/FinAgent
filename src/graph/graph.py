"""
LangGraph orchestration graph — main pipeline.

Graph flow:
  START -> fetch_node -> bull_r1 -> bear_r1
        -> conditional_edge(should_rebut?)
            ├─ True -> bull_r2 -> bear_r2 -> reviewer
            └─ False -> reviewer (skip)
        -> output_node -> END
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


# ── Graph node functions ──────────────────────────────────────────────────

def _fetch_node(state: AgentState) -> dict:
    """Stage 0: Fetch financial data from akshare or PDF."""
    wm = state["wm"]
    stock_code = state.get("stock_code", "")
    pdf_path = state.get("pdf_path")
    year = state.get("year")

    wm.stage = "FETCH"

    if stock_code:
        wm = fetch_all(stock_code, year=year)
    elif pdf_path:
        wm = _extract_from_pdf(wm, pdf_path)
    else:
        wm.errors.append("必须提供 --stock 或 --pdf 参数")
        wm.stage = "ERROR"

    errors = list(wm.errors)
    if errors:
        return {"wm": wm, "stage": "ERROR", "errors": errors}

    print(f"[LangGraph] Stage 0 done: data fetched for {wm.extracted_data.company_name}")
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
    wm = state["wm"]
    wm.stage = "DEBATE_R1"
    print("[LangGraph] Stage 1a: Bull Agent...")

    llm_a = create_llm_a()
    model_override = os.getenv("BULL_MODEL", "")
    if model_override:
        llm_a.model_name = model_override

    view, tokens = run_bull_subgraph(llm_a, wm, is_round_2=False)
    wm.bull_view_r1 = view
    wm.total_tokens += tokens

    return {"wm": wm}


def _bear_r1_node(state: AgentState) -> dict:
    """Stage 1b: Bear agent round 1 (Provider B)."""
    wm = state["wm"]
    print("[LangGraph] Stage 1b: Bear Agent...")

    llm_b = create_llm_b()
    model_override = os.getenv("BEAR_MODEL", "")
    if model_override:
        llm_b.model_name = model_override

    view, tokens = run_bear_subgraph(llm_b, wm, is_round_2=False)
    wm.bear_view_r1 = view
    wm.total_tokens += tokens

    return {"wm": wm}


def _check_rebut(state: AgentState) -> Literal["rebut", "skip"]:
    """Conditional edge: decide whether to trigger debate round 2."""
    wm = state["wm"]
    if _should_rebut(wm):
        return "rebut"
    return "skip"


def _bull_r2_node(state: AgentState) -> dict:
    """Stage 2a: Bull rebuttal round 2 (Provider A)."""
    wm = state["wm"]
    wm.stage = "DEBATE_R2"
    print("[LangGraph] Stage 2a: Bull Rebuttal...")

    llm_a = create_llm_a()
    model_override = os.getenv("BULL_MODEL", "")
    if model_override:
        llm_a.model_name = model_override

    view, tokens = run_bull_subgraph(llm_a, wm, is_round_2=True)
    wm.bull_view_r2 = view
    wm.total_tokens += tokens

    return {"wm": wm}


def _bear_r2_node(state: AgentState) -> dict:
    """Stage 2b: Bear rebuttal round 2 (Provider B)."""
    wm = state["wm"]
    print("[LangGraph] Stage 2b: Bear Rebuttal...")

    llm_b = create_llm_b()
    model_override = os.getenv("BEAR_MODEL", "")
    if model_override:
        llm_b.model_name = model_override

    view, tokens = run_bear_subgraph(llm_b, wm, is_round_2=True)
    wm.bear_view_r2 = view
    wm.total_tokens += tokens

    return {"wm": wm}


def _reviewer_node(state: AgentState) -> dict:
    """Stage 3: Reviewer arbitration (Provider B, T=0.1)."""
    wm = state["wm"]
    wm.stage = "REVIEW"
    print("[LangGraph] Stage 3: Reviewer...")

    llm_b = create_llm_b()
    llm_b.temperature = 0.1
    model_override = os.getenv("REVIEWER_MODEL", "")
    if model_override:
        llm_b.model_name = model_override

    judgment, tokens = run_reviewer_subgraph(llm_b, wm)
    wm.reviewer_judgment = judgment
    wm.total_tokens += tokens
    wm.stage = "REVIEW_DONE"

    return {"wm": wm}


def _output_node(state: AgentState) -> dict:
    """Stage 4: Generate final Markdown report."""
    wm = state["wm"]
    wm.stage = "OUTPUT"
    report = render_markdown_report(wm)
    print(f"[LangGraph] Done in {wm.elapsed_seconds:.1f}s, {wm.total_tokens} tokens used")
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

    graph.add_edge("reviewer", "output")
    graph.add_edge("output", END)

    return graph.compile()


_compiled_graph = None


def _get_graph():
    global _compiled_graph
    if _compiled_graph is None:
        _compiled_graph = _build_graph()
    return _compiled_graph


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

    # Validate providers via env vars
    has_a = bool(os.getenv("LLM_A_API_KEY"))
    has_b = bool(os.getenv("LLM_B_API_KEY"))
    if not has_a and not has_b:
        raise RuntimeError("没有配置任何 LLM provider。请在 .env 中设置 LLM_A_API_KEY 和 LLM_B_API_KEY。")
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
