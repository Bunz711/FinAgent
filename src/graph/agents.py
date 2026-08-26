"""
LangGraph agent subgraph builders and LLM helpers.
v4.0.1: five-dimension analysis replaces Bull/Bear debate.

Reusable infrastructure (kept):
  - create_llm_a/b() factories
  - _emit() streaming event emitter
  - _make_agent_subgraph() generic tool-calling loop builder
  - _invoke_llm_streaming(), _run_subgraph_with_retry()
  - _extract_json(), _count_tokens(), _build_source_data_map()

New (v4.0.1):
  - run_dimension_analysis() — runs one dimension via LLM
  - run_synthesis() — combines 5 dimensions + fact check into summary
"""
from __future__ import annotations

import json
import os
from threading import Lock
from typing import Annotated, Callable, Literal, Optional, TypedDict

# Protects wm.total_tokens during parallel dimension analysis
_TOKEN_LOCK = Lock()

import httpx
from langchain_core.messages import (
    AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage,
)
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from src.data_fetcher.adapter import DIMENSION_CONTEXT_BUILDERS
from src.graph.tools import ALL_TOOLS, source_data_context, tool_node as shared_tool_node
from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import (
    DimensionAnalysis,
    WorkingMemory,
)
from src.prompts import DIMENSION_PROMPTS
from src.prompts.synthesis import SYNTHESIS_SYSTEM_PROMPT, SYNTHESIS_USER_TEMPLATE

MAX_TOOL_ROUNDS = 3  # 实测 growth/profitability 各跑 4-6 轮，3 轮足够
MAX_WRAP_ROUNDS = 2  # wrap_up 硬上限：超过后强制输出 JSON，防止无界循环
MAX_PARSE_RETRIES = 2


class AnalysisCancelledError(Exception):
    """用户取消分析时抛出，用于中断在途的 LLM/工具循环。"""


# ── Streaming event emitter ─────────────────────────────────────────────────

def _emit(config: AnalysisConfig, event_type: str, stage: str = "",
          message: str = "", **metadata):
    """
    Emit a streaming event. If config.stream_callback is set, routes to
    GUI/Web queue. Otherwise falls back to print() for CLI.
    """
    if config.stream_callback and not config.is_cancelled():
        from src.ui.streaming import StreamEvent
        config.stream_callback(StreamEvent(
            event_type=event_type,
            stage=stage,
            message=message,
            metadata=metadata,
        ))
    else:
        # CLI fallback
        if event_type == "stage_start":
            stage_labels = {
                "fetch": "Stage 0: 数据获取",
                "data_quality": "Stage 1: 数据质量核验",
                "dimensions": "Stage 2: 五维度并行分析",
                "growth": "Stage 2a: 成长性分析",
                "profitability": "Stage 2b: 盈利能力分析",
                "financial_health": "Stage 2c: 财务健康分析",
                "operational_efficiency": "Stage 2d: 运营效率分析",
                "valuation": "Stage 2e: 估值分析",
                "fact_check": "Stage 3: 事实核验",
                "synthesis": "Stage 4: 综合结论",
                "output": "Stage 5: 报告生成",
            }
            label = stage_labels.get(stage, stage)
            print(f"[LangGraph] {label}...")
        elif event_type == "token":
            pass  # CLI accumulates then prints, no per-token output
        elif event_type == "tool_call":
            _print_tool_calls([metadata])
        elif event_type in ("llm_text", "info"):
            print(message)
        elif event_type == "error":
            print(f"[错误] {message}")


# ── LLM factories ───────────────────────────────────────────────────────────

def _create_http_client() -> httpx.Client:
    proxy = os.getenv("LLM_PROXY", "")
    if proxy:
        return httpx.Client(proxy=proxy)
    return httpx.Client(proxy=None)


def create_llm_a(config: Optional[AnalysisConfig] = None, api_key=None,
                 base_url=None, model=None) -> ChatOpenAI:
    """Create ChatOpenAI for Provider A (default: DeepSeek)."""
    override = config.llm_config_overrides.get("A", {}) if config else {}
    _api_key = api_key or override.get("api_key") or os.getenv("LLM_A_API_KEY", "")
    _base_url = base_url or override.get("base_url") or os.getenv("LLM_A_BASE_URL", "https://api.deepseek.com")
    _model = model or override.get("model") or os.getenv("LLM_A_MODEL", "deepseek-chat")
    return ChatOpenAI(
        model=_model, api_key=_api_key, base_url=_base_url,
        temperature=0.3, max_tokens=4096, timeout=120, max_retries=3,
        streaming=True,
        model_kwargs={"stream_options": {"include_usage": True}},
        http_client=_create_http_client(),
    )


def create_llm_b(config: Optional[AnalysisConfig] = None, api_key=None,
                 base_url=None, model=None) -> ChatOpenAI:
    """Create ChatOpenAI for Provider B (default: GPT-4o)."""
    override = config.llm_config_overrides.get("B", {}) if config else {}
    _api_key = api_key or override.get("api_key") or os.getenv("LLM_B_API_KEY", "")
    _base_url = base_url or override.get("base_url") or os.getenv("LLM_B_BASE_URL", "https://api.openai.com/v1")
    _model = model or override.get("model") or os.getenv("LLM_B_MODEL", "gpt-4o")
    return ChatOpenAI(
        model=_model, api_key=_api_key, base_url=_base_url,
        temperature=0.3, max_tokens=4096, timeout=120, max_retries=3,
        streaming=True,
        model_kwargs={"stream_options": {"include_usage": True}},
        http_client=_create_http_client(),
    )


# ── Agent subgraph types ────────────────────────────────────────────────────

class _AgentSubState(TypedDict):
    """Internal state for a single agent's tool-calling loop."""
    messages: Annotated[list[BaseMessage], add_messages]
    round_count: int


# ── Streaming LLM invocation ────────────────────────────────────────────────

def _invoke_llm_streaming(config: AnalysisConfig, llm_bound,
                          messages: list[BaseMessage]) -> AIMessage:
    """Invoke LLM with token-level streaming output. Returns complete AIMessage."""
    accumulated: Optional[AIMessage] = None

    for chunk in llm_bound.stream(messages):
        if accumulated is None:
            accumulated = chunk
        else:
            accumulated = accumulated + chunk

        chunk_content = getattr(chunk, 'content', '') or ''
        if chunk_content and config.streaming_enabled:
            _emit(config, "token", message=chunk_content)

    if accumulated is None:
        return AIMessage(content="")

    usage_meta = getattr(accumulated, 'usage_metadata', None) or {}
    response_meta = getattr(accumulated, 'response_metadata', {}) or {}

    # Try multiple sources for token usage (DeepSeek streaming may not
    # populate usage_metadata; fall back to response_metadata, then estimation)
    if usage_meta and (usage_meta.get("input_tokens") or usage_meta.get("output_tokens")):
        response_meta["token_usage"] = {
            "prompt_tokens": usage_meta.get("input_tokens", 0),
            "completion_tokens": usage_meta.get("output_tokens", 0),
            "total_tokens": usage_meta.get("total_tokens", 0),
        }
    elif response_meta and response_meta.get("token_usage"):
        pass  # already set by the API
    else:
        # Fallback: rough estimation (DeepSeek ~2.5 chars/token for Chinese)
        content = getattr(accumulated, 'content', '') or ''
        prompt_chars = sum(
            len(getattr(m, 'content', '') or '') for m in messages
            if hasattr(m, 'content')
        )
        est_prompt = max(1, prompt_chars // 3)
        est_completion = max(1, len(content) // 3)
        response_meta["token_usage"] = {
            "prompt_tokens": est_prompt,
            "completion_tokens": est_completion,
            "total_tokens": est_prompt + est_completion,
        }

    tool_calls = getattr(accumulated, 'tool_calls', None)
    text_content = (getattr(accumulated, 'content', '') or '').strip()

    if tool_calls:
        for tc in tool_calls:
            _emit(config, "tool_call", name=tc.get("name", "unknown"),
                  args=tc.get("args", {}))
    elif text_content:
        stripped = text_content.strip()
        if stripped.startswith('{') or stripped.startswith('['):
            _emit(config, "info", message="  [分析完成]")
        else:
            _emit(config, "llm_text", message=text_content)

    final_msg = AIMessage(
        content=getattr(accumulated, 'content', ''),
        response_metadata=response_meta,
    )
    if tool_calls:
        final_msg.tool_calls = tool_calls

    return final_msg


def _print_tool_calls(tool_calls: list[dict]):
    """Print tool calls in human-readable format (CLI)."""
    for tc in tool_calls:
        name = tc.get("name", "unknown")
        args = tc.get("args", {})
        if name == "validate_financial_number_tool":
            print(f"  [校验] {args.get('field_path', '?')} = {args.get('claimed_value', '?')}")
        elif name == "calculate_growth_tool":
            print(f"  [计算] {args.get('current_value', '?')} vs {args.get('previous_value', '?')}")
        elif name == "get_historical_comparison_tool":
            print(f"  [历史趋势] {args.get('metric_name', '?')}")
        elif name == "get_industry_benchmark_tool":
            print(f"  [行业基准] {args.get('industry_name', '?')} / {args.get('metric', '?')}")
        elif name == "get_peer_comparison_tool":
            print(f"  [同行比较] {args.get('metric', '?')}")
        else:
            arg_str = ", ".join(f"{k}={v}" for k, v in args.items())
            print(f"  [工具] {name}({arg_str})")


# ── Generic agent subgraph builder ──────────────────────────────────────────

def _make_agent_subgraph(config: AnalysisConfig, llm: ChatOpenAI,
                         with_tools: bool = True):
    """
    Build a compiled agent subgraph.
    with_tools=True:  tool-calling loop (for dimension analysis).
    with_tools=False: single LLM call (for synthesis).
    """
    if with_tools:
        llm_bound = llm.bind_tools(ALL_TOOLS)
    else:
        llm_bound = llm

    def agent_node(state: _AgentSubState) -> dict:
        with config.tracer.trace_llm(llm.model_name) as ctx:
            if config.streaming_enabled:
                response = _invoke_llm_streaming(config, llm_bound, state["messages"])
            else:
                response = llm_bound.invoke(state["messages"])
            usage = response.response_metadata.get("token_usage", {})
            ctx.span.input_tokens = usage.get("prompt_tokens", 0)
            ctx.span.output_tokens = usage.get("completion_tokens", 0)
        return {"messages": [response]}

    if not with_tools:
        graph = StateGraph(_AgentSubState)
        graph.add_node("agent", agent_node)
        graph.add_edge(START, "agent")
        graph.add_edge("agent", END)
        return graph.compile()

    def should_continue(state: _AgentSubState) -> Literal["tools", "wrap_up", "parse"]:
        # 取消检查：已取消则直接收尾，不再发起新的 LLM 调用
        if config.is_cancelled():
            return "parse"
        messages = state["messages"]
        last_msg = messages[-1]
        if isinstance(last_msg, AIMessage) and last_msg.tool_calls:
            if state.get("round_count", 0) >= MAX_TOOL_ROUNDS:
                if state.get("wrap_count", 0) >= MAX_WRAP_ROUNDS:
                    # 已达 wrap_up 硬上限：丢弃 tool_calls，强制进入 JSON 输出阶段
                    return "parse"
                return "wrap_up"  # execute tools one last time, then force JSON output
            return "tools"
        return "parse"

    def wrap_up_fn(state: _AgentSubState) -> dict:
        """Execute tools from last message, then inject a final prompt."""
        last_msg = state["messages"][-1]
        # Execute the pending tool calls first (so ToolMessages are properly paired)
        result = shared_tool_node.invoke({"messages": [last_msg]})
        # Then add the wrap-up prompt
        result["messages"].append(HumanMessage(content=(
            "已达到最大工具调用轮次。请基于已有的工具结果和数据，"
            "直接输出最终的 JSON 分析结论，不要再调用工具。"
        )))
        return {
            "messages": result["messages"],
            "round_count": state.get("round_count", 0) + 1,
            "wrap_count": state.get("wrap_count", 0) + 1,
        }

    def tool_fn(state: _AgentSubState) -> dict:
        last_msg = state["messages"][-1]
        # Trace each tool call individually for accurate per-tool stats
        for tc in (last_msg.tool_calls or []):
            with config.tracer.trace_tool(tc.get("name", "?")) as tctx:
                # 参数截断，避免超大工具参数撑爆 trace 日志
                args = tc.get("args", {})
                if len(str(args)) > 500:
                    args = str(args)[:500] + "...(truncated)"
                tctx.span.metadata = {"args": args}
        try:
            result = shared_tool_node.invoke({"messages": [last_msg]})
        except Exception as e:
            error_msg = ToolMessage(
                content=f"工具执行错误: {e}",
                tool_call_id=last_msg.tool_calls[0]["id"]
                if last_msg.tool_calls else "error",
            )
            result = {"messages": [error_msg]}
        return {
            "messages": result["messages"],
            "round_count": state.get("round_count", 0) + 1,
        }

    def parse_fn(state: _AgentSubState) -> dict:
        messages = state["messages"]
        last_msg = messages[-1]
        if isinstance(last_msg, AIMessage) and getattr(last_msg, "tool_calls", None):
            # 丢弃残留 tool_calls（防死循环强制收尾时，最后一次输出可能仍带工具调用），
            # 否则解析阶段取不到最终文本，会进入无意义的空内容重试
            stripped = AIMessage(
                content=last_msg.content or "",
                response_metadata=last_msg.response_metadata,
            )
            messages = messages[:-1] + [stripped]
            if not (last_msg.content or "").strip():
                messages = messages + [HumanMessage(content=(
                    "请基于已有的工具结果直接输出最终的 JSON 分析结论，不要再调用工具。"))]
        return {"messages": messages}

    graph = StateGraph(_AgentSubState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tool_fn)
    graph.add_node("wrap_up", wrap_up_fn)
    graph.add_node("parse", parse_fn)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", should_continue, {
        "tools": "tools",
        "wrap_up": "wrap_up",
        "parse": "parse",
    })
    graph.add_edge("tools", "agent")
    graph.add_edge("wrap_up", "agent")  # back to agent for final JSON output
    graph.add_edge("parse", END)

    return graph.compile()


# ── JSON extraction helpers ─────────────────────────────────────────────────

def _extract_final_message(messages: list[BaseMessage]) -> str:
    """Extract final text content from message list."""
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and msg.content and not msg.tool_calls:
            return msg.content
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and msg.content:
            return msg.content
    return ""


def _count_tokens(messages: list[BaseMessage]) -> int:
    """Sum tokens from AIMessage metadata only (no estimation fallback)."""
    total = 0
    for msg in messages:
        if isinstance(msg, AIMessage):
            usage = msg.response_metadata.get("token_usage", {})
            if usage and usage.get("total_tokens", 0) > 0:
                total += usage["total_tokens"]
                continue
            usage_meta = getattr(msg, 'usage_metadata', None) or {}
            if usage_meta.get("total_tokens", 0) > 0:
                total += usage_meta["total_tokens"]
    return total


def _extract_json(text: str) -> dict:
    """Robust JSON extraction from LLM output."""
    import re
    m = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', text)
    if m:
        text = m.group(1)
    start = text.find('{')
    end = text.rfind('}')
    if start != -1 and end != -1 and end > start:
        text = text[start:end + 1]
    try:
        data = json.loads(text)
        # 形状校验：LLM 输出合法 JSON 数组/标量时视为解析失败，
        # 避免下游 data.get(...) AttributeError 导致维度静默消失
        if not isinstance(data, dict):
            return {"_parse_error": True, "raw": text, "reason": "JSON 不是对象"}
        return data
    except json.JSONDecodeError:
        return {"_parse_error": True, "raw": text}


# ── Subgraph invocation with parse retry ────────────────────────────────────

def _run_subgraph_with_retry(
    subgraph,
    initial_messages: list[BaseMessage],
    agent_name: str,
    config: Optional[AnalysisConfig] = None,
) -> tuple[list[BaseMessage], dict, int]:
    """
    Invoke subgraph and extract JSON, with automatic retry on parse failure.
    Implements LangGraph self-corrective pattern.

    On retry, rebuilds messages to exclude internal tool-calling history,
    keeping only the essential context (system + user + failed output + error feedback).
    This avoids add_messages reducer issues with stale tool_calls/tool_response IDs.

    若 config 提供且用户已取消（cancel_event 被设置），中断分析并抛出
    AnalysisCancelledError，由上层把该维度标记为跳过而非失败。
    """
    messages = list(initial_messages)
    last_error = ""

    for attempt in range(1 + MAX_PARSE_RETRIES):
        if config is not None and config.is_cancelled():
            raise AnalysisCancelledError(agent_name)
        result = subgraph.invoke({
            "messages": messages, "round_count": 0, "wrap_count": 0,
        })
        messages = result["messages"]
        final_text = _extract_final_message(messages)
        data = _extract_json(final_text)

        if "_parse_error" not in data:
            tokens = _count_tokens(messages)
            if attempt > 0:
                print(f"  [{agent_name}] JSON解析在第{attempt + 1}次尝试成功")
            return messages, data, tokens

        last_error = data.get("raw", final_text)[:500]
        if attempt >= MAX_PARSE_RETRIES:
            print(f"  [{agent_name}] JSON解析失败，使用错误占位数据")
            break

        print(f"  [{agent_name}] JSON解析失败(尝试{attempt + 1})，重试中...")
        # Rebuild messages for retry: keep only system prompt, user message,
        # the failed LLM output, and the error feedback.  Discard internal
        # tool-calling history to prevent add_messages from breaking
        # tool_calls/tool_response ID pairing on re-invoke.
        retry_messages = [
            m for m in initial_messages
            if isinstance(m, (SystemMessage, HumanMessage))
        ]
        # Append the failed AI output so the LLM sees what went wrong
        retry_messages.append(AIMessage(content=final_text[:2000]))
        retry_messages.append(HumanMessage(content=(
            f"你上一次的输出不是合法的 JSON 格式。"
            f"请严格按照要求的 JSON 格式重新输出。\n"
            f"错误详情: {last_error[:300]}"
        )))
        messages = retry_messages

    tokens = _count_tokens(messages)
    return messages, {"_parse_error": True, "raw": last_error}, tokens


# ── Source data map for validate tool ───────────────────────────────────────

def _build_source_data_map(wm: WorkingMemory) -> dict[str, float]:
    """Flatten WorkingMemory financial data into {field_path: value} dict."""
    ed = wm.extracted_data
    core = ed.core
    ik = ed.income_statement
    ib = ed.balance_sheet
    ic = ed.cash_flow
    ikr = ed.key_ratios

    data: dict[str, float] = {}

    def _add(prefix: str, fields: list[tuple[str, Optional[float]]]):
        for name, val in fields:
            if val is not None:
                data[f"extracted_data.{prefix}.{name}"] = val
                data[f"{prefix}.{name}"] = val

    _add("core", [
        ("revenue", core.revenue), ("revenue_yoy", core.revenue_yoy),
        ("net_profit", core.net_profit), ("net_profit_yoy", core.net_profit_yoy),
        ("gross_margin", core.gross_margin), ("net_margin", core.net_margin),
        ("roe", core.roe), ("debt_ratio", core.debt_ratio),
        ("operating_cash_flow", core.operating_cash_flow), ("eps", core.eps),
        ("current_ratio", core.current_ratio), ("pe_ratio", core.pe_ratio),
    ])
    if ik:
        _add("income_statement", [
            ("revenue", ik.revenue), ("operating_cost", ik.operating_cost),
            ("selling_expense", ik.selling_expense),
            ("admin_expense", ik.admin_expense), ("rd_expense", ik.rd_expense),
            ("operating_profit", ik.operating_profit),
            ("net_profit", ik.net_profit), ("net_profit_parent", ik.net_profit_parent),
        ])
    if ib:
        _add("balance_sheet", [
            ("total_assets", ib.total_assets), ("total_liabilities", ib.total_liabilities),
            ("equity_parent", ib.equity_parent), ("cash_equivalents", ib.cash_equivalents),
            ("inventory", ib.inventory), ("accounts_receivable", ib.accounts_receivable),
        ])
    if ic:
        _add("cash_flow", [
            ("operating_cash_flow", ic.operating_cash_flow),
            ("investing_cash_flow", ic.investing_cash_flow),
            ("financing_cash_flow", ic.financing_cash_flow),
            ("capex", ic.capex), ("free_cash_flow", ic.free_cash_flow),
        ])
    if ikr:
        _add("key_ratios", [
            ("gross_margin", ikr.gross_margin), ("net_margin", ikr.net_margin),
            ("roe", ikr.roe), ("roa", ikr.roa), ("debt_ratio", ikr.debt_ratio),
            ("current_ratio", ikr.current_ratio), ("quick_ratio", ikr.quick_ratio),
            ("eps", ikr.eps), ("bvps", ikr.bvps),
            ("asset_turnover", ikr.asset_turnover),
            ("inventory_turnover", ikr.inventory_turnover),
            ("revenue_yoy", ikr.revenue_yoy), ("net_profit_yoy", ikr.net_profit_yoy),
        ])
    return data


# ── v4.0.1: Dimension analysis ────────────────────────────────────────────────

def run_dimension_analysis(
    config: AnalysisConfig,
    llm: ChatOpenAI,
    dimension_name: str,
    wm: WorkingMemory,
) -> DimensionAnalysis:
    """
    Run a single dimension analysis via LLM subgraph.
    Builds dimension-specific data context, invokes LLM, parses JSON.
    """
    system_prompt, user_template = DIMENSION_PROMPTS[dimension_name]
    context_builder = DIMENSION_CONTEXT_BUILDERS[dimension_name]
    data_block = context_builder(wm)
    user_message = user_template.format(data_block=data_block)

    # growth and profitability benefit from tool calling (validate numbers,
    # calculate growth, check benchmarks). Other dimensions work fine with
    # data already in the prompt — binding tools just wastes token budget
    # on schema definitions.
    _needs_tools = dimension_name in ("growth", "profitability")
    subgraph = _make_agent_subgraph(config, llm, with_tools=_needs_tools)

    initial_messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]

    with source_data_context(_build_source_data_map(wm)):
        messages, data, tokens = _run_subgraph_with_retry(
            subgraph, initial_messages, f"Dimension[{dimension_name}]", config=config
        )
    # Thread-safe: _TOKEN_LOCK protects parallel accumulation
    with _TOKEN_LOCK:
        wm.total_tokens += tokens

    # 解析彻底失败（含重试后）：显式标记，不让空维度伪装成"分析完成"
    if "_parse_error" in data:
        raw_snippet = str(data.get("raw", ""))[:200]
        print(f"  [{dimension_name}] 解析失败，维度标记为 FAILED")
        wm.checklist_warnings.append(
            f"维度[{dimension_name}] LLM 输出解析失败: {raw_snippet}")
        return DimensionAnalysis(
            dimension=dimension_name,
            summary="[分析失败] LLM 输出无法解析为合法 JSON",
            key_metrics=[],
            key_findings=[f"[分析失败] 原始输出: {raw_snippet}"],
            risk_flags=["分析失败"],
            sentiment="neutral",
            confidence=0.0,
            raw_response=json.dumps(data, ensure_ascii=False),
        )

    return DimensionAnalysis(
        dimension=dimension_name,
        summary=data.get("summary", ""),
        key_metrics=data.get("key_metrics", []),
        key_findings=data.get("key_findings", []),
        risk_flags=data.get("risk_flags", []),
        sentiment=data.get("sentiment", "neutral"),
        confidence=data.get("confidence", 0.0),
        raw_response=json.dumps(data, ensure_ascii=False),
    )


# ── v4.0.1: Synthesis ─────────────────────────────────────────────────────────

def run_synthesis(
    config: AnalysisConfig,
    llm: ChatOpenAI,
    wm: WorkingMemory,
) -> dict:
    """
    Synthesize 5 dimension analyses + fact check into a summary report.
    Single LLM call, no tools.
    """
    # Build dimension summaries block
    dim_label = {
        "growth": "成长性", "profitability": "盈利能力",
        "financial_health": "财务健康", "operational_efficiency": "运营效率",
        "valuation": "估值分析",
    }
    dims_lines = []
    for dim_name in ["growth", "profitability", "financial_health",
                      "operational_efficiency", "valuation"]:
        da = wm.dimension_results.get(dim_name)
        label = dim_label.get(dim_name, dim_name)
        if not da:
            dims_lines.append(f"### {label}\n数据不足，未完成分析\n")
            continue
        dims_lines.append(
            f"### {label} (sentiment={da.sentiment}, confidence={da.confidence:.0%})"
        )
        dims_lines.append(f"总结: {da.summary}")
        dims_lines.append("关键发现:")
        for f in da.key_findings:
            dims_lines.append(f"  - {f}")
        if da.risk_flags:
            dims_lines.append("风险标记:")
            for r in da.risk_flags:
                dims_lines.append(f"  - {r}")
        dims_lines.append("")

    # Build fact check summary
    fc = wm.fact_check
    if fc:
        fc_block = (
            f"事实核验结果: 共{fc.total_claims}项数字声称, "
            f"通过{fc.verified_count}, 偏差{fc.mismatch_count}, "
            f"无法验证{fc.unverifiable_count}, "
            f"准确率{fc.accuracy_pct:.0%}"
        )
        if fc.mismatch_count > 0:
            fc_block += "\n偏差项:\n"
            for c in fc.claims:
                if c.status == "mismatch":
                    fc_block += (
                        f"  - {c.field_path}: 声称{c.claimed_value}, "
                        f"实际{c.actual_value}"
                    )
    else:
        fc_block = "未执行事实核验。"

    user_message = SYNTHESIS_USER_TEMPLATE.format(
        dimensions_block="\n".join(dims_lines),
        fact_check_block=fc_block,
    )

    subgraph = _make_agent_subgraph(config, llm, with_tools=False)

    initial_messages = [
        SystemMessage(content=SYNTHESIS_SYSTEM_PROMPT),
        HumanMessage(content=user_message),
    ]

    messages, data, tokens = _run_subgraph_with_retry(
        subgraph, initial_messages, "Synthesis", config=config
    )
    with _TOKEN_LOCK:
        wm.total_tokens += tokens

    return data
