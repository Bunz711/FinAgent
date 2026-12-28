"""
LangGraph orchestration graph — v4.0.1 five-dimension analysis pipeline.

Pipeline:
  START -> fetch -> data_quality -> [quality_gate]
    ├─ sufficient -> dispatch -> [growth | profitability | financial_health
    │              | operational_efficiency | valuation] (parallel)
    │              -> collect -> fact_check -> synthesis -> output -> END
    └─ insufficient -> output (warning) -> END
"""
from __future__ import annotations

import os
import time
from typing import Literal, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

from langgraph.graph import END, START, StateGraph
from openai import RateLimitError

from src.data_fetcher.akshare_fetcher import fetch_all
from src.data_fetcher.period import restrict_period
from src.graph.agents import (
    AnalysisCancelledError,
    _emit,
    _extract_json,
    create_llm_a,
    create_llm_b,
    run_dimension_analysis,
    run_synthesis,
)
from src.graph.data_quality import assess_data_quality
from src.graph.fact_check import auto_fact_check
from src.graph.narrative import staged_review
from src.graph.state import AgentState
from src.models.analysis_context import AnalysisConfig
from src.storage.model_limits import QuotaExceeded
from src.models.working_memory import (
    CoreFinancials,
    ExtractedData,
    WorkingMemory,
)
from src.output.report_generator import render_markdown_report
from src.prompts.extractor import EXTRACTOR_SYSTEM_PROMPT, EXTRACTOR_USER_TEMPLATE
from src.utils.pdf_parser import parse_pdf
from src.utils.tracer import PipelineTracer

# Dimension execution order (sequential)
DIMENSIONS = ["growth", "profitability", "financial_health",
              "operational_efficiency", "valuation"]

DIMENSION_LABELS = {
    "growth": "成长性", "profitability": "盈利能力",
    "financial_health": "财务健康", "operational_efficiency": "运营效率",
    "valuation": "估值分析",
}


# ── Stage 0: Data Pipeline ─────────────────────────────────────────────────

def _fetch_node(state: AgentState) -> dict:
    """Stage 0a: Fetch financial data from akshare or PDF."""
    config = state["config"]
    if config.is_cancelled():
        # 用户在数据获取阶段已取消：跳过整个分析
        state["wm"].stage = "CANCELLED"
        return {"wm": state["wm"], "stage": "CANCELLED"}
    _emit(config, "stage_start", stage="fetch")
    wm = state["wm"]
    stock_code = state.get("stock_code", "")
    pdf_path = state.get("pdf_path")
    year = state.get("year")

    wm.stage = "FETCH"

    with config.tracer.trace_step("fetch"):
        if stock_code:
            wm = fetch_all(stock_code, year=year)
        elif pdf_path:
            wm = _extract_from_pdf(config, wm, pdf_path)
        else:
            wm.errors.append("必须提供 --stock 或 --pdf 参数")
            wm.stage = "ERROR"

    errors = list(wm.errors)
    if errors:
        _emit(config, "error", stage="fetch", message="; ".join(errors))
        return {"wm": wm, "stage": "ERROR", "errors": errors}

    company = wm.extracted_data.company_name
    print(f"[LangGraph] Stage 0 done: data fetched for {company}")
    _emit(config, "stage_end", stage="fetch")
    return {"wm": wm, "stage": "FETCH"}


def _extract_from_pdf(config: AnalysisConfig, wm: WorkingMemory,
                      pdf_path: str) -> WorkingMemory:
    """Extract financial data from PDF using LLM (Provider A, T=0.0)."""
    text = parse_pdf(pdf_path)
    wm.report_meta.stock_code = "PDF"

    max_chars = 30000
    if len(text) > max_chars:
        print(f"[LangGraph] PDF text truncated ({len(text)} -> {max_chars} chars)")
    text = text[:max_chars]

    llm = create_llm_a(config)
    llm.temperature = 0.0
    model_override = os.getenv("EXTRACTOR_MODEL", "")
    if model_override:
        llm.model_name = model_override

    # LLM 调用重试（网络抖动场景，最多 2 次）
    response = None
    for attempt in range(2):
        try:
            with config.model_call(llm.model_name) as ctx:
                response = llm.invoke([
                    SystemMessage(content=EXTRACTOR_SYSTEM_PROMPT),
                    HumanMessage(content=EXTRACTOR_USER_TEMPLATE.format(text=text)),
                ])
                ctx.record_usage(response)
            break
        except (QuotaExceeded, RateLimitError):
            break
        except Exception as e:
            if attempt == 0:
                print(f"[LangGraph] PDF 抽取 LLM 调用失败，重试中: {e}")
    if response is None:
        wm.errors.append("PDF 抽取 LLM 调用失败")
        wm.stage = "EXTRACT_ERROR"
        return wm

    wm.total_tokens = config.tracer.total_tokens()

    data = _extract_json(response.content)

    def _money(v):
        # PDF 抽取的金额单位为元（见 extractor prompt），统一换算为亿元，
        # 与 akshare 路径（core 字段为亿元）保持一致，避免 adapter 误显示
        if isinstance(v, (int, float)):
            return v / 1e8
        return v

    core = CoreFinancials(
        revenue=_money(data.get("revenue")), revenue_yoy=data.get("revenue_yoy"),
        net_profit=_money(data.get("net_profit")), net_profit_yoy=data.get("net_profit_yoy"),
        gross_margin=data.get("gross_margin"), net_margin=data.get("net_margin"),
        roe=data.get("roe"), debt_ratio=data.get("debt_ratio"),
        operating_cash_flow=_money(data.get("operating_cash_flow")),
        eps=data.get("eps"), current_ratio=data.get("current_ratio"),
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


def _data_quality_node(state: AgentState) -> dict:
    """Stage 0b: Assess data completeness (deterministic, 0 tokens)."""
    config = state["config"]
    _emit(config, "stage_start", stage="data_quality")
    wm = restrict_period(state["wm"], state.get("year"))

    with config.tracer.trace_step("data_quality"):
        dq = assess_data_quality(wm)
        wm.data_quality = dq

        print(f"  [DataQuality] {dq.core_fields_fetched}/{dq.core_fields_total} "
              f"fields ({dq.completeness_pct:.0%}), reliability={dq.reliability}")
        if dq.anomaly_flags:
            for flag in dq.anomaly_flags:
                print(f"    [ANOMALY] {flag}")

    _emit(config, "stage_end", stage="data_quality")
    return {"wm": wm}


def _research_node(state: AgentState) -> dict:
    from src.application.planner import choose, execute

    config, wm = state["config"], state["wm"]
    if not config.question or wm.errors or config.is_cancelled():
        return {"wm": wm}
    _emit(config, "stage_start", stage="planner")
    ed = wm.extracted_data
    code, year = state["stock_code"], ed.fiscal_year
    if ed.stock_code != code or wm.report_meta.stock_code != code:
        raise ValueError("请求公司与快照不一致")
    plan = choose(config, config.question, code, year, ed.company_name)
    if not config.is_cancelled():
        wm.metadata.research = execute(plan, wm, code, year)
    _emit(config, "stage_end", stage="planner")
    return {"wm": wm}


def _quality_gate(state: AgentState) -> Literal["sufficient", "insufficient"]:
    """Conditional edge: data complete enough for analysis?"""
    if state["config"].is_cancelled() or state["wm"].metadata.research.get("mode") in ("facts", "decline"):
        return "insufficient"
    dq = state["wm"].data_quality
    if dq and dq.is_analysis_feasible():
        return "sufficient"
    print("[LangGraph] 数据不足，跳过分析阶段")
    return "insufficient"


# ── Stage 1: Fact Check ─────────────────────────────────────────────────────

def _fact_check_node(state: AgentState) -> dict:
    """Stage 3: Check structured facts and optionally classify narrative aliases."""
    config = state["config"]
    _emit(config, "stage_start", stage="fact_check")
    wm = state["wm"]

    with config.tracer.trace_step("fact_check"):
        fc = auto_fact_check(wm)
        wm.fact_check = fc
        staged_review(wm, config, contextual=True).dimensions()
        print(f"  [FactCheck] {fc.verified_count}/{fc.total_claims} verified "
              f"({fc.accuracy_pct:.0%} accuracy)")

    _emit(config, "stage_end", stage="fact_check")
    return {"wm": wm}


# ── Stage 3: Synthesis ──────────────────────────────────────────────────────

def _synthesis_node(state: AgentState) -> dict:
    """Stage 4: Combine 5 dimensions + fact check into summary (1 LLM call)."""
    config = state["config"]
    _emit(config, "stage_start", stage="synthesis")
    wm = state["wm"]

    with config.tracer.trace_step("synthesis"):
        llm = create_llm_b(config)
        llm.temperature = 0.1
        try:
            synthesis = run_synthesis(config, llm, wm)
        except (QuotaExceeded, RateLimitError):
            wm.checklist_warnings.append("模型配额不足，综合结论未生成")
            return {"wm": wm}
        if "_parse_error" in synthesis:
            print("[LangGraph] WARNING: 综合结论解析失败，将输出降级报告")
            wm.checklist_warnings.append(
                "综合结论 LLM 输出解析失败，报告部分字段为空")
        # Store synthesis result in a special key in dimension_results
        wm.dimension_results["_synthesis"] = staged_review(wm, config, synthesis, contextual=True).synthesis(synthesis)  # type: ignore

    _emit(config, "stage_end", stage="synthesis")
    return {"wm": wm}


# ── Stage 4: Output ─────────────────────────────────────────────────────────

def _output_node(state: AgentState) -> dict:
    """Stage 5: Generate report + metadata."""
    config = state["config"]
    _emit(config, "stage_start", stage="output")
    wm = state["wm"]
    wm.stage = "OUTPUT"
    withheld = wm.metadata.narrative_audit.get("withheld", 0)
    if withheld:
        wm.checklist_warnings.append(f"正文有 {withheld} 处数字未通过核验，已隐藏相关内容。")

    # Populate analysis metadata for reproducibility
    import uuid
    from datetime import datetime as dt
    budget = config.model_budget
    wm.metadata.run_id = str(budget.analysis_id if budget and not budget.claim else uuid.uuid4())
    wm.metadata.timestamp = dt.now().isoformat()
    wm.metadata.model_a = os.getenv("LLM_A_MODEL", "deepseek-chat")
    wm.metadata.model_b = os.getenv("LLM_B_MODEL", "gpt-4o")
    wm.metadata.total_tokens = config.tracer.total_tokens()
    wm.metadata.missing_usage = config.tracer.missing_usage()
    if config.tracer.llm_calls():
        wm.total_tokens = wm.metadata.total_tokens
    if wm.data_quality:
        wm.metadata.data_completeness = wm.data_quality.completeness_pct
    if wm.fact_check:
        wm.metadata.fact_check_accuracy = wm.fact_check.accuracy_pct

    with config.tracer.trace_step("output"):
        report = render_markdown_report(wm)
        print(f"[LangGraph] Done in {wm.elapsed_seconds:.1f}s, "
              f"{config.tracer.total_tokens()} tokens used")

    _emit(config, "stage_end", stage="output")
    return {"wm": wm, "report": report, "stage": "OUTPUT"}


# ── Graph builder ────────────────────────────────────────────────────────────

def _analyze_dimensions_node(state: AgentState) -> dict:
    """Run all 5 dimensions in parallel via ThreadPoolExecutor."""
    config = state["config"]
    wm = state["wm"]
    _emit(config, "stage_start", stage="dimensions")
    print("[LangGraph] Stage 2: 五维度并行分析...")

    limited = set()
    limit_lock = Lock()

    def _run_dim(dim_name: str):
        if config.is_cancelled():
            return dim_name, None
        label = DIMENSION_LABELS.get(dim_name, dim_name)
        _emit(config, "stage_start", stage=dim_name)
        print(f"[LangGraph]   -> {label}分析...")
        try:
            with config.tracer.trace_step(dim_name):
                llm = create_llm_a(config)
                result = run_dimension_analysis(config, llm, dim_name, wm)
        except (QuotaExceeded, RateLimitError):
            with limit_lock:
                limited.add(dim_name)
            _emit(config, "error", stage=dim_name, message=f"{label}分析受模型配额限制")
            result = None
        except AnalysisCancelledError:
            # 用户取消：该维度直接跳过（不标记为失败），不再发起新的 LLM 调用
            print(f"[LangGraph]   -- {label}分析已取消")
            return dim_name, None
        except Exception as e:
            _emit(config, "error", stage=dim_name, message=f"{label}分析失败: {e}")
            print(f"[LangGraph]   !! {label}分析失败: {e}")
            result = None
        _emit(config, "stage_end", stage=dim_name)
        return dim_name, result

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {pool.submit(_run_dim, d): d for d in DIMENSIONS}
        for fut in as_completed(futures):
            dim_name, result = fut.result()
            if result is not None:
                wm.dimension_results[dim_name] = result

    if limited and not config.is_cancelled():
        wm.checklist_warnings.append("模型配额不足，未完成维度 " + ", ".join(sorted(limited)))
        if not wm.dimension_results:
            wm.errors.append("模型配额不足，未生成分析结果")
    _emit(config, "stage_end", stage="dimensions")
    # If all dimensions were cancelled, mark stage so downstream skips
    if not wm.dimension_results:
        wm.stage = "CANCELLED"
    return {"wm": wm}


def _cancelled_gate(state: AgentState) -> Literal["proceed", "skip"]:
    """Skip fact_check + synthesis if analysis was cancelled."""
    if state["wm"].stage == "CANCELLED":
        return "skip"
    return "proceed"


def _build_graph():
    """Build the v4.0.1 LangGraph analysis pipeline."""
    graph = StateGraph(AgentState)

    # Stage 0
    graph.add_node("fetch", _fetch_node)
    graph.add_node("data_quality", _data_quality_node)

    # Stage 1: parallel dimensions
    graph.add_node("analyze_dimensions", _analyze_dimensions_node)

    # Stage 2 + 3
    graph.add_node("fact_check", _fact_check_node)
    graph.add_node("synthesis", _synthesis_node)

    # Stage 4
    graph.add_node("output", _output_node)

    # Edges
    graph.add_edge(START, "fetch")
    graph.add_edge("fetch", "data_quality")
    graph.add_node("research", _research_node)
    graph.add_edge("data_quality", "research")
    graph.add_conditional_edges("research", _quality_gate, {
        "sufficient": "analyze_dimensions",
        "insufficient": "output",
    })
    graph.add_conditional_edges("analyze_dimensions", _cancelled_gate, {
        "proceed": "fact_check",
        "skip": "output",
    })
    graph.add_edge("fact_check", "synthesis")
    graph.add_edge("synthesis", "output")
    graph.add_edge("output", END)

    return graph.compile()


_compiled_graph = None


def _get_graph():
    global _compiled_graph
    if _compiled_graph is None:
        _compiled_graph = _build_graph()
    return _compiled_graph


# ── Public entry point ──────────────────────────────────────────────────────

def analyze_with_langgraph(
    config: Optional[AnalysisConfig] = None,
    stock_code: Optional[str] = None,
    pdf_path: Optional[str] = None,
    year: Optional[str] = None,
) -> WorkingMemory:
    """
    Run the full v4.0.1 analysis pipeline.

    Args:
        config: Runtime configuration (streaming, LLM overrides, etc.).
        stock_code: A-share stock code (e.g., "600519")
        pdf_path: Path to PDF annual report
        year: Fiscal year (auto-detect latest if None)

    Returns:
        WorkingMemory with full analysis results
    """
    if config is None:
        config = AnalysisConfig()

    start_time = time.monotonic()
    tracer = PipelineTracer()
    config.tracer = tracer
    tracer.start_session(stock_code=stock_code or "PDF", budget=config.model_budget)

    # Validate providers
    has_a = config.has_provider("A")
    has_b = config.has_provider("B")
    if not has_a and not has_b:
        raise RuntimeError(
            "请先在 .env 中配置 LLM_A_API_KEY 和 LLM_B_API_KEY，"
            "或在 Web/GUI 设置中填写 API Key。"
        )
    if not has_a or not has_b:
        missing = "B" if has_a else "A"
        print(f"[LangGraph] WARNING: Provider {missing} 未配置，部分功能不可用。")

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
        "excel_path": None,
        "config": config,
    }

    graph = _get_graph()
    return _invoke_analysis(graph, initial_state, start_time)


def _invoke_analysis(graph, state: AgentState, start_time: float) -> WorkingMemory:
    config = state["config"]
    try:
        wm = graph.invoke(state)["wm"]
        wm.elapsed_seconds = time.monotonic() - start_time
        wm.metadata.elapsed_seconds = wm.elapsed_seconds
        if config.local_history:
            # Direct graph calls (including frozen evals) retain their local store.
            from src.application.history import persist
            from src.utils import run_store
            persist(wm, run_store, config.is_cancelled())
        return wm
    finally:
        config.tracer.close()


def run_analysis_on_wm(
    wm: WorkingMemory,
    config: Optional[AnalysisConfig] = None,
) -> WorkingMemory:
    """
    Run analysis on an already-fetched WorkingMemory (skips fetch stage).
    Used by interactive mode when data was fetched upfront.
    """
    if config is None:
        config = AnalysisConfig()

    start_time = time.monotonic()
    tracer = PipelineTracer()
    config.tracer = tracer
    tracer.start_session(stock_code=wm.extracted_data.stock_code or "interactive", budget=config.model_budget)

    initial_state: AgentState = {
        "stock_code": wm.extracted_data.stock_code or "",
        "pdf_path": None,
        "year": wm.extracted_data.fiscal_year,
        "wm": wm,
        "messages": [],
        "stage": "FETCH",
        "errors": [],
        "report": "",
        "excel_path": None,
        "config": config,
    }

    # Build analysis-only graph (skip fetch, start from data_quality)
    graph = _build_analysis_only_graph()
    return _invoke_analysis(graph, initial_state, start_time)


def _build_analysis_only_graph():
    """Build graph that skips fetch (for interactive mode)."""
    graph = StateGraph(AgentState)

    graph.add_node("data_quality", _data_quality_node)
    graph.add_node("analyze_dimensions", _analyze_dimensions_node)
    graph.add_node("fact_check", _fact_check_node)
    graph.add_node("synthesis", _synthesis_node)
    graph.add_node("output", _output_node)

    graph.add_edge(START, "data_quality")
    graph.add_node("research", _research_node)
    graph.add_edge("data_quality", "research")
    graph.add_conditional_edges("research", _quality_gate, {
        "sufficient": "analyze_dimensions",
        "insufficient": "output",
    })
    graph.add_conditional_edges("analyze_dimensions", _cancelled_gate, {
        "proceed": "fact_check",
        "skip": "output",
    })
    graph.add_edge("fact_check", "synthesis")
    graph.add_edge("synthesis", "output")
    graph.add_edge("output", END)

    return graph.compile()
