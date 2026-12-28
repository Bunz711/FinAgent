"""
Observability tracer for LangGraph multi-agent pipeline.

Records every LLM call, tool execution, and pipeline stage with timing
and token usage. Writes structured JSON log for post-hoc analysis.

Usage:
    from src.utils.tracer import PipelineTracer

    tracer = PipelineTracer()
    tracer.start_session(stock_code="600519")

    with tracer.trace_step("fetch"):
        # ... do work ...

    with tracer.trace_llm("deepseek-chat") as ctx:
        response = llm.invoke(...)
        ctx.record_usage(response)

    with tracer.trace_tool("calculate_growth") as ctx:
        result = tool_fn(...)
        ctx.output_preview = str(result)[:200]

    tracer.close()
"""
import json
import os
import time
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


@dataclass
class Span:
    """A single trace span for a step, LLM call, or tool execution."""
    type: str  # "step" | "llm" | "tool"
    name: str
    start_ms: float
    duration_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class _LLMCtx:
    """Context for an LLM span, filled after invocation."""
    span: Span

    def record_usage(self, message):
        """Read a single response. Cache and reasoning counts are subsets."""
        meta = getattr(message, "usage_metadata", None) or {}
        raw = (getattr(message, "response_metadata", None) or {}).get("token_usage") or {}
        for usage, i, o in ((meta, "input_tokens", "output_tokens"),
                            (raw, "prompt_tokens", "completion_tokens")):
            if usage.get(i) is None or usage.get(o) is None:
                continue
            total = usage[i] + usage[o]
            if total <= 0 or usage.get("total_tokens", total) != total:
                continue
            self.span.input_tokens, self.span.output_tokens = usage[i], usage[o]
            self.span.metadata.update({
                "usage_source": "provider",
                "cached_tokens": (meta.get("input_token_details") or {}).get(
                    "cache_read", raw.get("prompt_cache_hit_tokens")),
                "reasoning_tokens": (meta.get("output_token_details") or {}).get(
                    "reasoning", (raw.get("completion_tokens_details") or {}).get("reasoning_tokens")),
            })
            return


@dataclass
class _ToolCtx:
    """Context for a tool span, filled after execution."""
    span: Span


class PipelineTracer:
    """
    Thread-safe tracer that records spans across the analysis pipeline.

    On close, writes the trace to `analysis_logs/` directory as JSON.
    """

    def __init__(self):
        self._spans: list[Span] = []
        self._start_time: float = 0.0
        self._stage = ContextVar("pipeline_stage", default=None)
        self._correlation = {}
        self._lock = threading.Lock()
        self._stock_code: str = ""
        self._output_dir: Path = Path("analysis_logs")

    @property
    def current_stage(self):
        return self._stage.get()

    def start_session(self, stock_code: str = "", budget=None):
        """Begin a new tracing session."""
        self._spans.clear()
        self._start_time = time.monotonic()
        self._correlation = {}
        if budget is not None:
            self._correlation["analysis_id"] = str(budget.analysis_id)
            if budget.claim:
                self._correlation.update(task_id=str(budget.claim.task), attempt_no=budget.claim.attempt)
        self._stock_code = stock_code

    @contextmanager
    def trace_step(self, name: str):
        """Trace a pipeline stage (fetch, bull_r1, bear_r1, etc.)."""
        start = time.monotonic()
        span = Span(type="step", name=name, start_ms=time.time() * 1000)
        token = self._stage.set(name)
        try:
            yield
        finally:
            self._stage.reset(token)
            span.duration_ms = (time.monotonic() - start) * 1000
            with self._lock:
                self._spans.append(span)
            _print_step_span(span)

    @contextmanager
    def trace_llm(self, model: str):
        """Trace an LLM invocation. Fill input_tokens/output_tokens after."""
        start = time.monotonic()
        span = Span(type="llm", name=model, start_ms=time.time() * 1000)
        span.metadata["usage_source"] = "missing"
        ctx = _LLMCtx(span)
        try:
            yield ctx
        finally:
            span.duration_ms = (time.monotonic() - start) * 1000
            span.input_tokens = ctx.span.input_tokens
            span.output_tokens = ctx.span.output_tokens
            span.metadata = ctx.span.metadata
            with self._lock:
                self._spans.append(span)
            _print_llm_span(span)

    @contextmanager
    def trace_tool(self, tool_name: str):
        """Trace a tool execution."""
        start = time.monotonic()
        span = Span(type="tool", name=tool_name, start_ms=time.time() * 1000)
        ctx = _ToolCtx(span)
        try:
            yield ctx
        finally:
            span.duration_ms = (time.monotonic() - start) * 1000
            if ctx.span.metadata:
                span.metadata = ctx.span.metadata
            with self._lock:
                self._spans.append(span)
            # Tool spans are verbose; don't print per-call

    def llm_calls(self) -> int:
        with self._lock:
            return sum(s.type == "llm" for s in self._spans)

    def missing_usage(self) -> int:
        with self._lock:
            return sum(s.type == "llm" and s.metadata.get("usage_source") != "provider"
                       for s in self._spans)

    def total_tokens(self) -> int:
        """Sum known usage only. Check missing_usage before reporting a complete total."""
        with self._lock:
            return sum(
                s.input_tokens + s.output_tokens
                for s in self._spans if s.type == "llm"
            )

    def close(self):
        """Write trace log to file and print summary."""
        total_ms = (time.monotonic() - self._start_time) * 1000
        with self._lock:
            spans = list(self._spans)

        summary = _build_summary(spans, total_ms)

        # Print summary
        print(f"\n{'='*60}")
        print(f"  Pipeline Trace Summary")
        print(f"{'='*60}")
        for line in summary:
            print(f"  {line}")
        print(f"{'='*60}\n")

        # Write JSON log
        try:
            os.makedirs(self._output_dir, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = self._output_dir / f"trace_{self._stock_code}_{ts}_{uuid.uuid4().hex[:8]}.json"
            payload = {
                **self._correlation,
                "stock_code": self._stock_code,
                "timestamp": datetime.now().isoformat(),
                "total_duration_ms": round(total_ms, 1),
                "summary_lines": summary,
                "missing_usage": self.missing_usage(),
                "spans": [
                    {
                        "type": s.type,
                        "name": s.name,
                        "start_ms": round(s.start_ms, 1),
                        "duration_ms": round(s.duration_ms, 1),
                        "input_tokens": s.input_tokens,
                        "output_tokens": s.output_tokens,
                        **({"metadata": s.metadata} if s.metadata else {}),
                    }
                    for s in spans
                ],
            }
            with open(filename, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            print(f"[Tracer] 追踪日志已保存: {filename}\n")
        except Exception as e:
            print(f"[Tracer] 日志写入失败: {e}")


# ── Print helpers ──────────────────────────────────────────────────────

def _print_step_span(span: Span):
    label = {
        "fetch": "[FETCH]", "data_quality": "[QUALITY]",
        "growth": "[GROWTH]", "profitability": "[PROFIT]",
        "financial_health": "[HEALTH]", "operational_efficiency": "[EFF]",
        "valuation": "[VALUE]", "fact_check": "[FACT]",
        "synthesis": "[SYNTH]", "output": "[OUTPUT]",
    }.get(span.name, f"[{span.name}]")
    print(f"  {label} {span.duration_ms:.0f}ms")


def _print_llm_span(span: Span):
    if span.metadata.get("usage_source") != "provider":
        print(f"    -> LLM: {span.name} | {span.duration_ms:.0f}ms | 用量未知")
        return
    tok = span.input_tokens + span.output_tokens
    print(f"    -> LLM: {span.name} | {span.duration_ms:.0f}ms | {tok} tokens "
          f"(in={span.input_tokens}, out={span.output_tokens})")


def _build_summary(spans: list[Span], total_ms: float) -> list[str]:
    """Build summary lines from spans."""
    lines = [f"总耗时: {total_ms/1000:.1f}s", ""]

    # Per-stage timing
    step_spans = [s for s in spans if s.type == "step"]
    if step_spans:
        lines.append("各阶段耗时:")
        for s in step_spans:
            bar = "#" * max(1, int(s.duration_ms / total_ms * 40))
            lines.append(f"  {s.name:12s} {bar} {s.duration_ms:.0f}ms")
        lines.append("")

    # LLM stats
    llm_spans = [s for s in spans if s.type == "llm"]
    if llm_spans:
        total_in = sum(s.input_tokens for s in llm_spans)
        total_out = sum(s.output_tokens for s in llm_spans)
        total_llm_ms = sum(s.duration_ms for s in llm_spans)
        unique_models = set(s.name for s in llm_spans)
        lines.append(f"LLM 调用: {len(llm_spans)}次, 模型={unique_models}")
        missing = sum(s.metadata.get("usage_source") != "provider" for s in llm_spans)
        lines.append(f"  用量未知: {missing} 次")
        lines.append(f"  已知 tokens: {total_in + total_out} (输入{total_in} + 输出{total_out})")
        lines.append(f"  LLM 累计耗时: {total_llm_ms/1000:.1f}s")

    # Tool stats
    tool_spans = [s for s in spans if s.type == "tool"]
    if tool_spans:
        from collections import Counter
        tool_counts = Counter(s.name for s in tool_spans)
        lines.append("")
        lines.append("工具调用统计:")
        for name, count in tool_counts.most_common():
            lines.append(f"  {name}: {count}次")

    # Pipeline stages breakdown
    lines.append("")
    for s in step_spans:
        lines.append(f"  [{s.name}] {s.duration_ms:.0f}ms")

    return lines
