"""
LangGraph agent subgraphs for Bull, Bear, and Reviewer agents.

Each agent subgraph runs an independent tool-calling loop:
  START -> agent_node (LLM + bind_tools)
        -> conditional_edge:
            ├─ tool_calls -> tool_node -> agent_node (max 5 rounds)
            └─ no tool_calls -> parse_output -> END

Reuses existing system prompts, data context builder, and JSON extraction logic.
Includes automatic JSON parse retry when LLM output is malformed.
"""
from __future__ import annotations

import json
import os
from typing import Annotated, Callable, Literal, Optional, TypedDict

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from src.data_fetcher.adapter import build_data_context
from src.graph.tools import ALL_TOOLS, tool_node as shared_tool_node, set_source_data
from src.models.working_memory import (
    AgentView,
    Argument,
    ReviewerJudgment,
    WorkingMemory,
)
from src.prompts.bear import BEAR_SYSTEM_PROMPT
from src.prompts.bull import BULL_SYSTEM_PROMPT
from src.prompts.reviewer import REVIEWER_SYSTEM_PROMPT
from src.utils.tracer import tracer

MAX_TOOL_ROUNDS = 5
MAX_PARSE_RETRIES = 2

# Module-level streaming flag — set by main.py via --no-stream
_streaming_enabled = True

# Module-level streaming callback — set by UI for GUI streaming
_stream_callback: Optional[Callable] = None

# Module-level LLM config overrides — set by UI to override env vars
_llm_config_overrides: dict[str, dict[str, str]] = {}


def set_streaming(enabled: bool):
    """Enable/disable token-level streaming output."""
    global _streaming_enabled
    _streaming_enabled = enabled


def set_stream_callback(cb: Optional[Callable]):
    """Register a callback for streaming events (used by UI). Pass None to restore CLI print behavior."""
    global _stream_callback
    _stream_callback = cb


def set_llm_config_override(provider: str, config: dict[str, str]):
    """
    Override LLM config for a provider (\"A\" or \"B\").
    config keys: api_key, base_url, model
    """
    global _llm_config_overrides
    if config:
        _llm_config_overrides[provider.upper()] = config
    else:
        _llm_config_overrides.pop(provider.upper(), None)


def _emit(event_type: str, stage: str = "", message: str = "", **metadata):
    """
    Emit a streaming event. If a callback is registered, calls it.
    Otherwise, falls back to print() for CLI compatibility.
    """
    if _stream_callback:
        from src.ui.streaming import StreamEvent
        _stream_callback(StreamEvent(
            event_type=event_type,
            stage=stage,
            message=message,
            metadata=metadata,
        ))
    else:
        # CLI fallback — mirror existing print behavior
        if event_type == "stage_start":
            stage_labels = {
                "fetch": "Stage 0: 数据获取",
                "bull_r1": "Stage 1a: Bull Agent",
                "bear_r1": "Stage 1b: Bear Agent",
                "bull_r2": "Stage 2a: Bull Rebuttal",
                "bear_r2": "Stage 2b: Bear Rebuttal",
                "reviewer": "Stage 3: Reviewer",
                "checklist": "Stage 3.5: Checklist",
                "output": "Stage 4: 报告生成",
            }
            label = stage_labels.get(stage, stage)
            print(f"[LangGraph] {label}...")
        elif event_type == "token":
            pass  # CLI accumulates all tokens before printing, no per-token output
        elif event_type == "tool_call":
            _print_tool_calls([metadata])
        elif event_type in ("llm_text", "info"):
            print(message)
        elif event_type == "error":
            print(f"[错误] {message}")


# ── ChatOpenAI factory (mirrors GatewayConfig logic) ──────────────────────

def _create_http_client() -> httpx.Client:
    """Create httpx client matching GatewayConfig proxy behaviour."""
    proxy = os.getenv("LLM_PROXY", "")
    if proxy:
        return httpx.Client(proxy=proxy)
    return httpx.Client(proxy=None)


def create_llm_a(api_key=None, base_url=None, model=None) -> ChatOpenAI:
    """Create ChatOpenAI for Provider A (default: DeepSeek)."""
    # Priority: parameter > UI override > env var > default
    override = _llm_config_overrides.get("A", {})
    _api_key = api_key or override.get("api_key") or os.getenv("LLM_A_API_KEY", "")
    _base_url = base_url or override.get("base_url") or os.getenv("LLM_A_BASE_URL", "https://api.deepseek.com")
    _model = model or override.get("model") or os.getenv("LLM_A_MODEL", "deepseek-chat")
    return ChatOpenAI(
        model=_model,
        api_key=_api_key,
        base_url=_base_url,
        temperature=0.3,
        max_tokens=4096,
        timeout=120,
        max_retries=3,
        streaming=True,
        model_kwargs={"stream_options": {"include_usage": True}},
        http_client=_create_http_client(),
    )


def create_llm_b(api_key=None, base_url=None, model=None) -> ChatOpenAI:
    """Create ChatOpenAI for Provider B (default: GPT-4o)."""
    # Priority: parameter > UI override > env var > default
    override = _llm_config_overrides.get("B", {})
    _api_key = api_key or override.get("api_key") or os.getenv("LLM_B_API_KEY", "")
    _base_url = base_url or override.get("base_url") or os.getenv("LLM_B_BASE_URL", "https://api.openai.com/v1")
    _model = model or override.get("model") or os.getenv("LLM_B_MODEL", "gpt-4o")
    return ChatOpenAI(
        model=_model,
        api_key=_api_key,
        base_url=_base_url,
        temperature=0.3,
        max_tokens=4096,
        timeout=120,
        max_retries=3,
        streaming=True,
        model_kwargs={"stream_options": {"include_usage": True}},
        http_client=_create_http_client(),
    )


# ── Agent subgraph internal state ────────────────────────────────────────

class _AgentSubState(TypedDict):
    """Internal state for a single agent's tool-calling loop."""
    messages: Annotated[list[BaseMessage], add_messages]
    round_count: int


# ── Streaming LLM helper ─────────────────────────────────────────────────

def _invoke_llm_streaming(llm_bound, messages: list[BaseMessage]) -> AIMessage:
    """
    Invoke LLM with token-level streaming output.

    Emits events via _emit() for each chunk:
      - token: per-token text (UI streams in real-time; CLI accumulates silently)
      - tool_call: after loop, one event per tool call with args as metadata
      - info: JSON output summary (\"[分析完成]\")
      - llm_text: non-JSON plain text (printed directly in CLI)

    Returns the complete AIMessage (including tool_calls) from accumulated chunks.
    """
    accumulated: Optional[AIMessage] = None

    for chunk in llm_bound.stream(messages):
        if accumulated is None:
            accumulated = chunk
        else:
            accumulated = accumulated + chunk

        # Emit each text token for real-time UI streaming
        chunk_content = getattr(chunk, 'content', '') or ''
        if chunk_content and _streaming_enabled:
            _emit("token", message=chunk_content)

    if accumulated is None:
        return AIMessage(content="")

    # Extract token usage from streaming metadata
    usage_meta = getattr(accumulated, 'usage_metadata', None) or {}
    response_meta = getattr(accumulated, 'response_metadata', {}) or {}

    if usage_meta:
        response_meta["token_usage"] = {
            "prompt_tokens": usage_meta.get("input_tokens", 0),
            "completion_tokens": usage_meta.get("output_tokens", 0),
            "total_tokens": usage_meta.get("total_tokens", 0),
        }

    # ── Emit tool calls or final text ────────────────────────────────────
    tool_calls = getattr(accumulated, 'tool_calls', None)
    text_content = (getattr(accumulated, 'content', '') or '').strip()

    if tool_calls:
        for tc in tool_calls:
            _emit("tool_call", name=tc.get("name", "unknown"), args=tc.get("args", {}))
    elif text_content:
        stripped = text_content.strip()
        if stripped.startswith('{') or stripped.startswith('['):
            _emit("info", message="  [分析完成]")
        else:
            _emit("llm_text", message=text_content)

    final_msg = AIMessage(
        content=getattr(accumulated, 'content', ''),
        response_metadata=response_meta,
    )

    if tool_calls:
        final_msg.tool_calls = tool_calls

    return final_msg


def _print_tool_calls(tool_calls: list[dict]):
    """Print tool calls in a human-readable format."""
    for tc in tool_calls:
        name = tc.get("name", "unknown")
        args = tc.get("args", {})

        if name == "validate_financial_number_tool":
            field = args.get("field_path", "?")
            value = args.get("claimed_value", "?")
            print(f"  [校验] {field} = {value}")
        elif name == "calculate_growth_tool":
            cur = args.get("current_value", "?")
            prev = args.get("previous_value", "?")
            periods = args.get("periods", 1)
            label = f"{periods}年CAGR" if periods > 1 else "同比"
            print(f"  [计算] {label}: {cur} vs {prev}")
        elif name == "get_historical_comparison_tool":
            metric = args.get("metric_name", "?")
            points = len(args.get("history_data", []))
            print(f"  [历史趋势] {metric} ({points}年数据)")
        elif name == "get_industry_benchmark_tool":
            industry = args.get("industry_name", "?")
            metric = args.get("metric", "?")
            print(f"  [行业基准] {industry} / {metric}")
        elif name == "get_peer_comparison_tool":
            metric = args.get("metric", "?")
            print(f"  [同行比较] {metric}")
        else:
            arg_str = ", ".join(f"{k}={v}" for k, v in args.items())
            print(f"  [工具] {name}({arg_str})")


# ── Generic agent subgraph builder ────────────────────────────────────────

def _make_agent_subgraph(llm: ChatOpenAI, with_tools: bool = True):
    """
    Build a compiled agent subgraph.

    When with_tools=True: tool-calling loop (for Bull/Bear).
    When with_tools=False: simple single-call (for Reviewer/Extractor).

    The subgraph uses _AgentSubState internally.
    """
    if with_tools:
        llm_bound = llm.bind_tools(ALL_TOOLS)
    else:
        llm_bound = llm

    def agent_node(state: _AgentSubState) -> dict:
        with tracer.trace_llm(llm.model_name) as ctx:
            if _streaming_enabled:
                response = _invoke_llm_streaming(llm_bound, state["messages"])
            else:
                response = llm_bound.invoke(state["messages"])
            usage = response.response_metadata.get("token_usage", {})
            ctx.span.input_tokens = usage.get("prompt_tokens", 0)
            ctx.span.output_tokens = usage.get("completion_tokens", 0)
        return {"messages": [response]}

    if not with_tools:
        # Simple graph: just one LLM call
        graph = StateGraph(_AgentSubState)
        graph.add_node("agent", agent_node)
        graph.add_edge(START, "agent")
        graph.add_edge("agent", END)
        return graph.compile()

    def should_continue(state: _AgentSubState) -> Literal["tools", "parse"]:
        messages = state["messages"]
        last_msg = messages[-1]
        if isinstance(last_msg, AIMessage) and last_msg.tool_calls:
            if state.get("round_count", 0) >= MAX_TOOL_ROUNDS:
                return "parse"
            return "tools"
        return "parse"

    def tool_fn(state: _AgentSubState) -> dict:
        last_msg = state["messages"][-1]
        tool_names = [tc.get("name", "?") for tc in (last_msg.tool_calls or [])]
        with tracer.trace_tool(",".join(tool_names)) as tctx:
            try:
                result = shared_tool_node.invoke({"messages": [last_msg]})
                # Capture tool outputs for trace
                tctx.span.metadata = {
                    "tool_calls": [
                        {"name": tc.get("name", "?"), "args": tc.get("args", {})}
                        for tc in (last_msg.tool_calls or [])
                    ]
                }
            except Exception as e:
                # Inject error as ToolMessage so the LLM can self-correct
                error_msg = ToolMessage(
                    content=f"工具执行错误: {e}",
                    tool_call_id=last_msg.tool_calls[0]["id"] if last_msg.tool_calls else "error",
                )
                result = {"messages": [error_msg]}
                tctx.span.metadata = {"error": str(e)}
        return {
            "messages": result["messages"],
            "round_count": state.get("round_count", 0) + 1,
        }

    def parse_fn(state: _AgentSubState) -> dict:
        return state

    graph = StateGraph(_AgentSubState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tool_fn)
    graph.add_node("parse", parse_fn)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", should_continue, {
        "tools": "tools",
        "parse": "parse",
    })
    graph.add_edge("tools", "agent")
    graph.add_edge("parse", END)

    return graph.compile()


def _extract_final_message(messages: list[BaseMessage]) -> str:
    """Extract the final text content from the message list."""
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and msg.content and not msg.tool_calls:
            return msg.content
    # Fallback: last AI message even if it has tool calls
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and msg.content:
            return msg.content
    return ""


def _count_tokens(messages: list[BaseMessage]) -> int:
    """Sum total_tokens from all AIMessage. Reads from both response_metadata (non-streaming) and usage_metadata (streaming)."""
    total = 0
    for msg in messages:
        if isinstance(msg, AIMessage):
            # Primary: response_metadata.token_usage (set by _invoke_llm_streaming or invoke())
            usage = msg.response_metadata.get("token_usage", {})
            if usage:
                total += usage.get("total_tokens", 0)
                continue
            # Fallback: usage_metadata (streaming without stream_options)
            usage_meta = getattr(msg, 'usage_metadata', None) or {}
            total += usage_meta.get("total_tokens", 0)
    return total


def _extract_json(text: str) -> dict:
    """Robust JSON extraction from LLM output (mirrors old BaseAgent logic)."""
    import re
    m = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', text)
    if m:
        text = m.group(1)
    start = text.find('{')
    end = text.rfind('}')
    if start != -1 and end != -1 and end > start:
        text = text[start:end + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"_parse_error": True, "raw": text}


# ── Subgraph invocation with parse retry ─────────────────────────────────

def _run_subgraph_with_retry(
    subgraph,
    initial_messages: list[BaseMessage],
    agent_name: str,
) -> tuple[list[BaseMessage], dict, int]:
    """
    Invoke subgraph and extract JSON, with automatic retry on parse failure.

    When LLM output is malformed JSON, appends an error feedback message
    and re-invokes the subgraph (up to MAX_PARSE_RETRIES times). This
    implements the LangGraph self-corrective pattern without human-in-the-loop.

    Returns: (final_messages, parsed_data, total_tokens)
    """
    messages = list(initial_messages)
    last_error = ""

    for attempt in range(1 + MAX_PARSE_RETRIES):
        result = subgraph.invoke({"messages": messages, "round_count": 0})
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
            print(f"  [{agent_name}] JSON解析失败 {MAX_PARSE_RETRIES + 1} 次，使用错误占位数据")
            break

        print(f"  [{agent_name}] JSON解析失败(尝试{attempt + 1}/{MAX_PARSE_RETRIES + 1})，重试中...")
        # Append error feedback as HumanMessage to trigger self-correction
        retry_prompt = (
            f"你上一次的输出不是合法的 JSON 格式。请严格按照要求的 JSON 格式重新输出。\n"
            f"错误详情: {last_error[:300]}"
        )
        messages.append(HumanMessage(content=retry_prompt))

    tokens = _count_tokens(messages)
    return messages, {"_parse_error": True, "raw": last_error}, tokens


# ── Source data map for validate tool ──────────────────────────────────

def _build_source_data_map(wm: WorkingMemory) -> dict[str, float]:
    """Flatten WorkingMemory data into a field_path -> value dict for the validate tool."""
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
                data[f"{prefix}.{name}"] = val  # short form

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
            ("selling_expense", ik.selling_expense), ("admin_expense", ik.admin_expense),
            ("rd_expense", ik.rd_expense), ("operating_profit", ik.operating_profit),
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
            ("eps", ikr.eps), ("bvps", ikr.bvps), ("asset_turnover", ikr.asset_turnover),
            ("inventory_turnover", ikr.inventory_turnover),
            ("revenue_yoy", ikr.revenue_yoy), ("net_profit_yoy", ikr.net_profit_yoy),
        ])
    return data


# ── Bull subgraph wrapper ─────────────────────────────────────────────────

def run_bull_subgraph(
    llm: ChatOpenAI,
    wm: WorkingMemory,
    is_round_2: bool = False,
) -> AgentView:
    """
    Run the Bull agent subgraph and return an AgentView.

    Builds the user message from WorkingMemory data context and prior
    debate history (if round 2), then runs the tool-calling loop.
    """
    subgraph = _make_agent_subgraph(llm)
    system_prompt = BULL_SYSTEM_PROMPT
    data_context = build_data_context(wm)

    # Register source data so validate tool can compare against ground truth
    set_source_data(_build_source_data_map(wm))

    # Build prior debate context
    prior = ""
    if is_round_2 and wm.bear_view_r2 is not None:
        prior += "\n\n【上一轮辩论】\n"
        prior += f"Bull R1: {json.dumps(_view_to_simple_dict(wm.bull_view_r1), ensure_ascii=False, indent=2)}\n"
        prior += f"Bear R1: {json.dumps(_view_to_simple_dict(wm.bear_view_r1), ensure_ascii=False, indent=2)}\n"
        prior += f"Bear R2 反驳: {json.dumps(_view_to_simple_dict(wm.bear_view_r2), ensure_ascii=False, indent=2)}\n"
        prior += "\n请针对 Bear 的反驳进行回应，可以坚持也可以修正自己的观点。"

    user_message = f"""以下是待分析的财务数据：

{data_context}

{prior}

请从乐观角度分析以上财务数据，输出 JSON 格式的论点列表。"""

    initial_messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]

    messages, data, tokens = _run_subgraph_with_retry(subgraph, initial_messages, "Bull")

    return _parse_bull_view(data, model=llm.model_name, is_round_2=is_round_2), tokens


# ── Source field normalization ──────────────────────────────────────────

# Whitelist of valid source_field paths (all actual fields in WorkingMemory)
_VALID_FIELDS = {
    "extracted_data.core.revenue", "extracted_data.core.revenue_yoy",
    "extracted_data.core.net_profit", "extracted_data.core.net_profit_yoy",
    "extracted_data.core.gross_margin", "extracted_data.core.net_margin",
    "extracted_data.core.roe", "extracted_data.core.debt_ratio",
    "extracted_data.core.operating_cash_flow", "extracted_data.core.eps",
    "extracted_data.core.current_ratio", "extracted_data.core.pe_ratio",
    "extracted_data.income_statement.revenue", "extracted_data.income_statement.operating_cost",
    "extracted_data.income_statement.selling_expense", "extracted_data.income_statement.admin_expense",
    "extracted_data.income_statement.rd_expense", "extracted_data.income_statement.operating_profit",
    "extracted_data.income_statement.net_profit", "extracted_data.income_statement.net_profit_parent",
    "extracted_data.balance_sheet.total_assets", "extracted_data.balance_sheet.total_liabilities",
    "extracted_data.balance_sheet.equity_parent", "extracted_data.balance_sheet.cash_equivalents",
    "extracted_data.balance_sheet.inventory", "extracted_data.balance_sheet.accounts_receivable",
    "extracted_data.cash_flow.operating_cash_flow", "extracted_data.cash_flow.investing_cash_flow",
    "extracted_data.cash_flow.financing_cash_flow", "extracted_data.cash_flow.capex",
    "extracted_data.cash_flow.free_cash_flow",
    "extracted_data.key_ratios.gross_margin", "extracted_data.key_ratios.net_margin",
    "extracted_data.key_ratios.roe", "extracted_data.key_ratios.roa",
    "extracted_data.key_ratios.debt_ratio", "extracted_data.key_ratios.current_ratio",
    "extracted_data.key_ratios.quick_ratio", "extracted_data.key_ratios.eps",
    "extracted_data.key_ratios.bvps", "extracted_data.key_ratios.asset_turnover",
    "extracted_data.key_ratios.inventory_turnover",
    "extracted_data.key_ratios.revenue_yoy", "extracted_data.key_ratios.net_profit_yoy",
    "extracted_data.history_revenue", "extracted_data.history_net_profit",
    "extracted_data.history_roe", "extracted_data.history_gross_margin",
    "extracted_data.history_net_margin", "extracted_data.history_debt_ratio",
}

# LLM hallucination patterns -> correct field path
_FIELD_FIXES = {
    # historical_trends -> history_
    "historical_trends.gross_margin": "extracted_data.history_gross_margin",
    "historical_trends.roe": "extracted_data.history_roe",
    "historical_trends.revenue": "extracted_data.history_revenue",
    "historical_trends.net_profit": "extracted_data.history_net_profit",
    "historical_trends.net_margin": "extracted_data.history_net_margin",
    "historical_trends.debt_ratio": "extracted_data.history_debt_ratio",
    # historical_xxx_trend -> history_xxx
    "historical_revenue_trend": "extracted_data.history_revenue",
    "historical_net_profit_trend": "extracted_data.history_net_profit",
    "historical_roe_trend": "extracted_data.history_roe",
    "historical_gross_margin_trend": "extracted_data.history_gross_margin",
    "historical_net_margin_trend": "extracted_data.history_net_margin",
    "historical_debt_ratio_trend": "extracted_data.history_debt_ratio",
    # balance_sheet.cash -> cash_equivalents
    "balance_sheet.cash": "extracted_data.balance_sheet.cash_equivalents",
    # balance_sheet.receivables -> accounts_receivable
    "balance_sheet.receivables": "extracted_data.balance_sheet.accounts_receivable",
    # income_statement.total_revenue/cost -> revenue/operating_cost
    "income_statement.total_revenue": "extracted_data.income_statement.revenue",
    "income_statement.total_cost": "extracted_data.income_statement.operating_cost",
    # balance_sheet.inventory (correct but might be prefixed)
    "balance_sheet.inventory": "extracted_data.balance_sheet.inventory",
    "balance_sheet.total_assets": "extracted_data.balance_sheet.total_assets",
    "balance_sheet.total_liabilities": "extracted_data.balance_sheet.total_liabilities",
    # cash_flow sub-fields
    "cash_flow.operating_cash_flow": "extracted_data.cash_flow.operating_cash_flow",
    "cash_flow.capex": "extracted_data.cash_flow.capex",
    "cash_flow.free_cash_flow": "extracted_data.cash_flow.free_cash_flow",
    # income_statement sub-fields
    "income_statement.revenue": "extracted_data.income_statement.revenue",
    "income_statement.operating_profit": "extracted_data.income_statement.operating_profit",
    "income_statement.net_profit_parent": "extracted_data.income_statement.net_profit_parent",
    # key_ratios sub-fields
    "key_ratios.roe": "extracted_data.key_ratios.roe",
    "key_ratios.inventory_turnover": "extracted_data.key_ratios.inventory_turnover",
    "key_ratios.gross_margin": "extracted_data.key_ratios.gross_margin",
    # cashflow (no underscore) -> cash_flow
    "cashflow.operating_cashflow": "extracted_data.cash_flow.operating_cash_flow",
    "cashflow.free_cashflow": "extracted_data.cash_flow.free_cash_flow",
    "cashflow.capex": "extracted_data.cash_flow.capex",
    "cashflow.investing_cashflow": "extracted_data.cash_flow.investing_cash_flow",
    "cashflow.financing_cashflow": "extracted_data.cash_flow.financing_cash_flow",
    # balance_sheet.monetary_funds -> cash_equivalents
    "balance_sheet.monetary_funds": "extracted_data.balance_sheet.cash_equivalents",
    # *_trend patterns (with full prefix)
    "extracted_data.historical_revenue_trend": "extracted_data.history_revenue",
    "extracted_data.historical_net_profit_trend": "extracted_data.history_net_profit",
    "extracted_data.historical_roe_trend": "extracted_data.history_roe",
    "extracted_data.historical_gross_margin_trend": "extracted_data.history_gross_margin",
    "extracted_data.historical_net_margin_trend": "extracted_data.history_net_margin",
    "extracted_data.historical_debt_ratio_trend": "extracted_data.history_debt_ratio",
    # cashflow variants with full prefix
    "extracted_data.cashflow.operating_cashflow": "extracted_data.cash_flow.operating_cash_flow",
    "extracted_data.cashflow.free_cashflow": "extracted_data.cash_flow.free_cash_flow",
    "extracted_data.cashflow.capex": "extracted_data.cash_flow.capex",
    "extracted_data.cashflow.investing_cashflow": "extracted_data.cash_flow.investing_cash_flow",
    "extracted_data.cashflow.financing_cashflow": "extracted_data.cash_flow.financing_cash_flow",
    # balance_sheet.monetary_funds with full prefix
    "extracted_data.balance_sheet.monetary_funds": "extracted_data.balance_sheet.cash_equivalents",
}


def _normalize_source_fields(raw_fields: list[str]) -> list[str]:
    """
    Validate and correct source_field paths from LLM output.

    Strategy:
    1. If path already has full prefix and is valid -> keep
    2. If path matches a known hallucination pattern -> fix
    3. Try auto-prefixing with extracted_data. and fuzzy matching
    4. If still invalid -> log warning, keep original
    """
    if not raw_fields:
        return raw_fields

    fixed = []
    for f in raw_fields:
        # Already valid
        if f in _VALID_FIELDS:
            fixed.append(f)
            continue

        # Known hallucination pattern (without prefix)
        if f in _FIELD_FIXES:
            fixed.append(_FIELD_FIXES[f])
            continue

        # Try with extracted_data. prefix
        prefixed = f"extracted_data.{f}"
        if prefixed in _VALID_FIELDS:
            fixed.append(prefixed)
            continue

        # Try fuzzy: extract the last 2 segments and match against valid fields
        # e.g. "extracted_data.historical_trends.gross_margin" -> try to match "*gross_margin"
        parts = f.split(".")
        if len(parts) >= 2:
            suffix = ".".join(parts[-2:])  # e.g. "core.revenue", "balance_sheet.cash_equivalents"
            candidates = [vf for vf in _VALID_FIELDS if vf.endswith(suffix)]
            if len(candidates) == 1:
                fixed.append(candidates[0])
                print(f"  [source_field] 自动修正: '{f}' -> '{candidates[0]}'")
                continue

        # Generic *_trend fixer: historical_xxx_trend -> history_xxx
        if "_trend" in f.lower() or "_trends" in f.lower():
            # Extract the base name: historical_revenue_trend -> revenue
            import re as _re
            base = f.rsplit(".", 1)[-1]  # last segment
            base = _re.sub(r'historical[_]?', '', base)
            base = _re.sub(r'[_]?trends?$', '', base)
            candidates = [vf for vf in _VALID_FIELDS if vf.endswith(f"history_{base}")]
            if len(candidates) == 1:
                print(f"  [source_field] 自动修正: '{f}' -> '{candidates[0]}'")
                fixed.append(candidates[0])
                continue

        # Generic cashflow fixer: cashflow -> cash_flow
        if "cashflow" in f.lower():
            corrected = f.replace("cashflow", "cash_flow").replace("cashflow", "cash_flow")
            # Also fix no-underscore field names: operating_cashflow -> operating_cash_flow
            corrected = _re.sub(r'operating_cashflow', 'operating_cash_flow', corrected)
            corrected = _re.sub(r'free_cashflow', 'free_cash_flow', corrected)
            if corrected in _VALID_FIELDS:
                print(f"  [source_field] 自动修正: '{f}' -> '{corrected}'")
                fixed.append(corrected)
                continue

        # Unrecognized — keep but warn
        print(f"  [source_field] 无法识别字段路径: '{f}'，可能是幻觉")
        fixed.append(f)

    return fixed


def _parse_bull_view(data: dict, model: str, is_round_2: bool) -> AgentView:
    """Parse LLM JSON output into an AgentView (mirrors BullAgent.parse_response)."""
    args_data = data.get("arguments", [])
    arguments = []
    for item in args_data:
        raw_fields = item.get("source_field", [])
        fixed_fields = _normalize_source_fields(raw_fields)
        arguments.append(Argument(
            index=item.get("index", len(arguments) + 1),
            claim=item.get("claim", ""),
            evidence=item.get("evidence", ""),
            source_field=fixed_fields,
            sentiment=item.get("sentiment", ""),
            confidence=item.get("confidence") if "confidence" in item else 0.0,
            refutes_bull_argument_index=item.get("refutes_bull_argument_index"),
        ))
        if not arguments[-1].source_field:
            print(f"[Bull/LG] 警告: 论点#{arguments[-1].index} 缺少 source_field，疑似幻觉")

    round_num = 2 if is_round_2 else 1
    overall = data.get("overall_sentiment", "")
    if not overall:
        pos_count = sum(1 for a in arguments if a.sentiment in ("positive", "看多", "bullish"))
        overall = "看多" if (len(arguments) > 0 and pos_count / len(arguments) >= 0.5) else "谨慎看多"

    return AgentView(
        agent="bull",
        model=model,
        overall_sentiment=overall,
        round=round_num,
        arguments=arguments,
        raw_response=json.dumps(data, ensure_ascii=False),
    )


# ── Bear subgraph wrapper ─────────────────────────────────────────────────

def run_bear_subgraph(
    llm: ChatOpenAI,
    wm: WorkingMemory,
    is_round_2: bool = False,
) -> AgentView:
    """Run the Bear agent subgraph and return an AgentView."""
    subgraph = _make_agent_subgraph(llm)
    system_prompt = BEAR_SYSTEM_PROMPT
    data_context = build_data_context(wm)

    set_source_data(_build_source_data_map(wm))

    # Bull context to refute
    bull_context = ""
    if wm.bull_view_r1 is not None:
        bull_context = "\n\n【Bull Agent 的看多论点（你需要反驳）】\n"
        bull_context += json.dumps(_view_to_simple_dict(wm.bull_view_r1), ensure_ascii=False, indent=2)

    prior = ""
    if is_round_2 and wm.bull_view_r2 is not None:
        prior += "\n\n【上一轮辩论】\n"
        prior += f"Bull R1: {json.dumps(_view_to_simple_dict(wm.bull_view_r1), ensure_ascii=False, indent=2)}\n"
        prior += f"Bear R1: {json.dumps(_view_to_simple_dict(wm.bear_view_r1), ensure_ascii=False, indent=2)}\n"
        prior += f"Bull R2 回应: {json.dumps(_view_to_simple_dict(wm.bull_view_r2), ensure_ascii=False, indent=2)}\n"
        prior += "\n请针对 Bull R2 的回应，坚持或调整你的观点。"

    user_message = f"""以下是待分析的财务数据：

{data_context}

{bull_context}

{prior}

请从风险视角分析以上财务数据，重点反驳 Bull 的论点（至少一半的论点需标注 refutes_bull_argument_index），输出 JSON 格式。"""

    initial_messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]

    messages, data, tokens = _run_subgraph_with_retry(subgraph, initial_messages, "Bear")

    return _parse_bear_view(data, model=llm.model_name, is_round_2=is_round_2), tokens


def _parse_bear_view(data: dict, model: str, is_round_2: bool) -> AgentView:
    """Parse LLM JSON output into an AgentView (mirrors BearAgent.parse_response)."""
    args_data = data.get("arguments", [])
    arguments = []
    for item in args_data:
        raw_fields = item.get("source_field", [])
        fixed_fields = _normalize_source_fields(raw_fields)
        arguments.append(Argument(
            index=item.get("index", len(arguments) + 1),
            claim=item.get("claim", ""),
            evidence=item.get("evidence", ""),
            source_field=fixed_fields,
            sentiment=item.get("sentiment", ""),
            confidence=item.get("confidence") if "confidence" in item else 0.0,
            refutes_bull_argument_index=item.get("refutes_bull_argument_index"),
        ))
        if not arguments[-1].source_field:
            print(f"[Bear/LG] 警告: 论点#{arguments[-1].index} 缺少 source_field，疑似幻觉")

    round_num = 2 if is_round_2 else 1
    overall = data.get("overall_sentiment", "")
    if not overall:
        neg_count = sum(1 for a in arguments if a.sentiment in ("negative", "看空", "bearish"))
        if len(arguments) > 0 and neg_count / len(arguments) >= 0.5:
            overall = "看空"
        elif neg_count > 0:
            overall = "中性偏空"
        else:
            overall = "谨慎看多"

    return AgentView(
        agent="bear",
        model=model,
        overall_sentiment=overall,
        round=round_num,
        arguments=arguments,
        raw_response=json.dumps(data, ensure_ascii=False),
    )


# ── Reviewer subgraph wrapper ─────────────────────────────────────────────

def run_reviewer_subgraph(
    llm: ChatOpenAI,
    wm: WorkingMemory,
) -> ReviewerJudgment:
    """Run the Reviewer agent subgraph and return a ReviewerJudgment."""
    subgraph = _make_agent_subgraph(llm, with_tools=False)
    system_prompt = REVIEWER_SYSTEM_PROMPT
    data_context = build_data_context(wm)

    set_source_data(_build_source_data_map(wm))

    bull_view = wm.bull_view_r2 if wm.bull_view_r2 else wm.bull_view_r1
    bear_view = wm.bear_view_r2 if wm.bear_view_r2 else wm.bear_view_r1

    debate_text = "\n\n【辩论内容】\n"
    debate_text += "=== Bull 多头观点 ===\n"
    debate_text += f"整体判断: {bull_view.overall_sentiment if bull_view else 'N/A'}\n"
    if bull_view:
        for a in bull_view.arguments:
            debate_text += f"论点#{a.index}: {a.claim}\n"
            debate_text += f"  证据: {a.evidence}\n"
            debate_text += f"  来源: {a.source_field}\n"
            debate_text += f"  置信度: {a.confidence}\n"

    debate_text += "\n=== Bear 空头观点 ===\n"
    debate_text += f"整体判断: {bear_view.overall_sentiment if bear_view else 'N/A'}\n"
    if bear_view:
        for a in bear_view.arguments:
            debate_text += f"论点#{a.index}: {a.claim}\n"
            debate_text += f"  证据: {a.evidence}\n"
            debate_text += f"  来源: {a.source_field}\n"
            debate_text += f"  置信度: {a.confidence}\n"
            if a.refutes_bull_argument_index:
                debate_text += f"  反驳Bull论点#{a.refutes_bull_argument_index}\n"

    user_message = f"""以下是原始财务数据（Ground Truth）：

{data_context}

{debate_text}

请作为仲裁者：
1. 逐条核对 Bull 和 Bear 的论点——数据是否准确？逻辑是否合理？
2. 判断哪些论点验证通过、哪些需要驳回
3. 给出整体结论、风险标记和核心洞察
4. 输出严格的 JSON 格式
"""

    initial_messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]

    messages, data, tokens = _run_subgraph_with_retry(subgraph, initial_messages, "Reviewer")

    return _parse_reviewer_judgment(data, model=llm.model_name), tokens


def _parse_reviewer_judgment(data: dict, model: str) -> ReviewerJudgment:
    """Parse LLM JSON output into a ReviewerJudgment (mirrors ReviewerAgent.parse_response)."""
    verified = []
    for v in data.get("verified_arguments", []):
        if isinstance(v, dict):
            verified.append(v)
        elif isinstance(v, int):
            verified.append({"argument_index": v})

    rejected = []
    for r in data.get("rejected_arguments", []):
        if isinstance(r, dict):
            rejected.append(r)

    overall = data.get("overall_sentiment", "")
    if not overall:
        bull_verified = sum(1 for v in verified if v.get("agent") == "bull")
        bear_verified = sum(1 for v in verified if v.get("agent") == "bear")
        if bull_verified > bear_verified:
            overall = "看多"
        elif bear_verified > bull_verified:
            overall = "看空"
        else:
            overall = "中性"

    return ReviewerJudgment(
        overall_sentiment=overall,
        confidence=data.get("confidence") if "confidence" in data else 0.0,
        verified_arguments=verified,
        rejected_arguments=rejected,
        risk_flags=data.get("risk_flags", []),
        core_insight=data.get("core_insight", ""),
        model=model,
        raw_response=json.dumps(data, ensure_ascii=False),
    )


# ── Interactive Chat Agent ────────────────────────────────────────────────

CHAT_SYSTEM_PROMPT = """你是一个专业的A股财务分析助手。你拥有以下真实财务数据来源：
- 公司核心财务指标（营收、净利润、毛利率、净利率、ROE、资产负债率等）
- 详细的利润表、资产负债表、现金流量表
- 关键财务比率
- 历史趋势数据（近4年）
- 行业基准和同行比较数据

**重要规则：**
1. 回答问题时，如果涉及具体数字，**必须调用 validate_financial_number_tool 校验**你引用的数字是否与源数据一致
2. 如果用户询问趋势或增长率，使用 calculate_growth_tool 和 get_historical_comparison_tool
3. 如果需要行业对比，使用 get_industry_benchmark_tool
4. 如果源数据中没有的指标，直接告诉用户"该数据未获取到"，**不要编造**
5. 回答要简洁、专业、准确，用中文回答
6. 每个财务数字后面标注单位（亿元、%、元等）
7. 如果没有调用工具校验过数据，需要在回答中说明"以下数据来自已获取的财务报告，未经本次校验"
8. 禁止使用 Markdown 格式：不要用 # 标题、加粗、表格、emoji 表情符号、分隔线。用纯文本段落和数字列表（1. 2. 3.）组织内容

用户可能问的问题类型：
- 查询具体财务数据（"毛利率是多少？"）
- 趋势分析（"近几年的营收变化如何？"）
- 行业对比（"这个ROE在行业中是什么水平？"）
- 财务健康度评估（"这家公司的负债水平健康吗？"）
- 估值相关（"目前的估值合理吗？"）
- 对报告结论的进一步追问（报告生成后）"""


def run_chat_agent(
    llm: ChatOpenAI,
    user_message: str,
    wm: WorkingMemory,
    chat_history: Optional[list[BaseMessage]] = None,
    report_text: Optional[str] = None,
) -> str:
    """
    Run a single-turn chat agent to answer a user question about the stock.

    Has access to all validation tools to ensure answers are grounded in
    real data. Uses Provider A (deepseek-chat) as specified.

    Args:
        llm: ChatOpenAI instance (Provider A).
        user_message: The user's question.
        wm: WorkingMemory with fetched financial data.
        chat_history: Previous chat messages (for multi-turn context).
        report_text: Optional generated report text for post-report Q&A.

    Returns:
        The agent's text response.
    """
    subgraph = _make_agent_subgraph(llm, with_tools=True)

    # Register source data for validate tool
    set_source_data(_build_source_data_map(wm))
    data_context = build_data_context(wm)

    # Build messages
    messages: list[BaseMessage] = []

    # System prompt with data context
    system_content = CHAT_SYSTEM_PROMPT + "\n\n" + f"【当前分析标的】\n{wm.extracted_data.company_name} ({wm.extracted_data.stock_code}) | 财年: {wm.extracted_data.fiscal_year}\n\n{data_context}"

    if report_text:
        # Truncate report to avoid blowing context window
        report_excerpt = report_text[:5000]
        if len(report_text) > 5000:
            report_excerpt += "\n\n...(报告已截断)..."
        system_content += f"\n\n【已生成的分析报告】\n{report_excerpt}"

    messages.append(SystemMessage(content=system_content))

    # Add chat history (keep last 6 messages for context)
    if chat_history:
        messages.extend(chat_history[-6:])

    messages.append(HumanMessage(content=user_message))

    # Run the subgraph
    result = subgraph.invoke({"messages": messages, "round_count": 0})
    result_messages: list[BaseMessage] = result["messages"]

    # Extract the final text response
    for msg in reversed(result_messages):
        if isinstance(msg, AIMessage) and msg.content and not msg.tool_calls:
            return msg.content

    # Fallback: last AI message
    for msg in reversed(result_messages):
        if isinstance(msg, AIMessage) and msg.content:
            return msg.content

    return "抱歉，无法生成回复。"


# ── Helpers ───────────────────────────────────────────────────────────────

def _view_to_simple_dict(view) -> list[dict]:
    """Simplified view for inclusion in prompts."""
    if view is None:
        return []
    return [{
        "index": a.index,
        "claim": a.claim,
        "evidence": a.evidence,
    } for a in view.arguments]
