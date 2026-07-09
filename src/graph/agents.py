"""
LangGraph agent subgraphs for Bull, Bear, and Reviewer agents.

Each agent subgraph runs an independent tool-calling loop:
  START -> agent_node (LLM + bind_tools)
        -> conditional_edge:
            ├─ tool_calls -> tool_node -> agent_node (max 5 rounds)
            └─ no tool_calls -> parse_output -> END

Reuses existing system prompts, data context builder, and JSON extraction logic.
"""
from __future__ import annotations

import json
import os
from typing import Annotated, Literal, Optional, TypedDict

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from src.data_fetcher.adapter import build_data_context
from src.graph.tools import ALL_TOOLS, tool_node as shared_tool_node
from src.models.working_memory import (
    AgentView,
    Argument,
    ReviewerJudgment,
    WorkingMemory,
)
from src.prompts.bear import BEAR_SYSTEM_PROMPT
from src.prompts.bull import BULL_SYSTEM_PROMPT
from src.prompts.reviewer import REVIEWER_SYSTEM_PROMPT

MAX_TOOL_ROUNDS = 5


# ── ChatOpenAI factory (mirrors GatewayConfig logic) ──────────────────────

def _create_http_client() -> httpx.Client:
    """Create httpx client matching GatewayConfig proxy behaviour."""
    proxy = os.getenv("LLM_PROXY", "")
    if proxy:
        return httpx.Client(proxy=proxy)
    return httpx.Client(proxy=None)


def create_llm_a() -> ChatOpenAI:
    """Create ChatOpenAI for Provider A (default: DeepSeek)."""
    return ChatOpenAI(
        model=os.getenv("LLM_A_MODEL", "deepseek-chat"),
        api_key=os.getenv("LLM_A_API_KEY", ""),
        base_url=os.getenv("LLM_A_BASE_URL", "https://api.deepseek.com"),
        temperature=0.3,
        max_tokens=4096,
        timeout=120,
        max_retries=3,
        http_client=_create_http_client(),
    )


def create_llm_b() -> ChatOpenAI:
    """Create ChatOpenAI for Provider B (default: GPT-4o)."""
    return ChatOpenAI(
        model=os.getenv("LLM_B_MODEL", "gpt-4o"),
        api_key=os.getenv("LLM_B_API_KEY", ""),
        base_url=os.getenv("LLM_B_BASE_URL", "https://api.openai.com/v1"),
        temperature=0.3,
        max_tokens=4096,
        timeout=120,
        max_retries=3,
        http_client=_create_http_client(),
    )


# ── Agent subgraph internal state ────────────────────────────────────────

class _AgentSubState(TypedDict):
    """Internal state for a single agent's tool-calling loop."""
    messages: Annotated[list[BaseMessage], add_messages]
    round_count: int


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
        response = llm_bound.invoke(state["messages"])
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
        result = shared_tool_node.invoke({"messages": [last_msg]})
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
    """Sum total_tokens from all AIMessage response_metadata."""
    total = 0
    for msg in messages:
        if isinstance(msg, AIMessage):
            usage = msg.response_metadata.get("token_usage", {})
            total += usage.get("total_tokens", 0)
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

    result = subgraph.invoke({"messages": initial_messages, "round_count": 0})
    final_text = _extract_final_message(result["messages"])
    data = _extract_json(final_text)
    tokens = _count_tokens(result["messages"])

    return _parse_bull_view(data, model=llm.model_name, is_round_2=is_round_2), tokens


def _parse_bull_view(data: dict, model: str, is_round_2: bool) -> AgentView:
    """Parse LLM JSON output into an AgentView (mirrors BullAgent.parse_response)."""
    args_data = data.get("arguments", [])
    arguments = []
    for item in args_data:
        arguments.append(Argument(
            index=item.get("index", len(arguments) + 1),
            claim=item.get("claim", ""),
            evidence=item.get("evidence", ""),
            source_field=item.get("source_field", []),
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

    result = subgraph.invoke({"messages": initial_messages, "round_count": 0})
    final_text = _extract_final_message(result["messages"])
    data = _extract_json(final_text)
    tokens = _count_tokens(result["messages"])

    return _parse_bear_view(data, model=llm.model_name, is_round_2=is_round_2), tokens


def _parse_bear_view(data: dict, model: str, is_round_2: bool) -> AgentView:
    """Parse LLM JSON output into an AgentView (mirrors BearAgent.parse_response)."""
    args_data = data.get("arguments", [])
    arguments = []
    for item in args_data:
        arguments.append(Argument(
            index=item.get("index", len(arguments) + 1),
            claim=item.get("claim", ""),
            evidence=item.get("evidence", ""),
            source_field=item.get("source_field", []),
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

    result = subgraph.invoke({"messages": initial_messages, "round_count": 0})
    final_text = _extract_final_message(result["messages"])
    data = _extract_json(final_text)
    tokens = _count_tokens(result["messages"])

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
