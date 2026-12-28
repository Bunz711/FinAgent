"""
AnalysisConfig — per-run runtime configuration.

Collected into a single dataclass that threads through the pipeline via AgentState.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import Event
from typing import Any, Callable, Optional


@dataclass
class AnalysisConfig:
    """Per-run runtime configuration (excludes persistent caches)."""

    # ── Streaming ──
    streaming_enabled: bool = False
    stream_callback: Optional[Callable] = None  # (StreamEvent) -> None

    # ── LLM config overrides ──
    llm_config_overrides: dict[str, dict[str, str]] = field(default_factory=dict)

    # ── Cancellation ──
    cancel_event: Optional[Event] = None  # set by Web UI to abort mid-analysis

    # ── Observability ──
    tracer: Optional[Any] = None  # per-run PipelineTracer instance

    # Direct callers retain local history. Application entry points own persistence.
    local_history: bool = True

    model_budget: Optional[Any] = None
    question: str | None = None

    def model_call(self, model: str):
        if self.model_budget is not None:
            return self.model_budget.invocation(self, model)
        return self.tracer.trace_llm(model)

    def is_cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def has_provider(self, key: str) -> bool:
        """Check whether Provider A/B is configured (env var or override)."""
        import os
        env_key = f"LLM_{key}_API_KEY"
        return bool(
            os.getenv(env_key)
            or self.llm_config_overrides.get(key, {}).get("api_key")
        )
