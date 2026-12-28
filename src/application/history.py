"""Persist the result only after the model calls and timing are complete."""
from __future__ import annotations

import os
from typing import Protocol
from uuid import UUID, uuid4

from src.models.working_memory import WorkingMemory
from src.output.report_generator import render_markdown_report
from src.utils import run_store
from src.settings import accounts_enabled


class History(Protocol):
    def save_run(self, wm: WorkingMemory, report_md: str, status: str) -> str: ...
    def list_runs(self, limit: int = 50) -> list[dict]: ...
    def get_run(self, run_id: str) -> dict | None: ...
    def delete_run(self, run_id: str) -> bool: ...


def configured_history(owner: UUID | None = None) -> History:
    if accounts_enabled() and owner is None:
        raise ValueError("Account mode requires an authenticated owner")
    if owner is not None and not os.environ.get("FINAGENT_DATABASE_URL"):
        raise ValueError("Owner isolation requires PostgreSQL")
    if not os.environ.get("FINAGENT_DATABASE_URL"):
        return run_store
    from src.storage.postgres import LOCAL_USER, PostgresHistory, get_engine
    return PostgresHistory(get_engine(), owner or LOCAL_USER)


def outcome(wm: WorkingMemory, cancelled: bool) -> str:
    if cancelled:
        return "cancelled"
    if wm.errors:
        return "failed"
    research = wm.metadata.research
    if research.get("mode") in ("facts", "decline"):
        if research.get("complete"):
            return "complete"
        return "partial" if research.get("answered") else "insufficient"
    if wm.data_quality and not wm.data_quality.is_analysis_feasible():
        return "insufficient"
    dims = wm.dimension_results

    def valid(dimension):
        summary = getattr(dimension, "summary", None)
        return isinstance(summary, str) and bool(summary.strip()) and not summary.lstrip().startswith("[分析失败]")

    keys = ("growth", "profitability", "financial_health", "operational_efficiency", "valuation")
    complete = sum(valid(dims.get(k)) for k in keys)
    if not complete:
        return "failed"
    synthesis = dims.get("_synthesis")
    if wm.fact_check and (wm.fact_check.mismatch_count or wm.fact_check.unverifiable_count):
        return "partial"
    if wm.metadata.narrative_audit.get("withheld"):
        return "partial"
    if complete < len(keys) or not isinstance(synthesis, dict) or "_parse_error" in synthesis:
        return "partial"
    summary = synthesis.get("one_line_summary")
    if not isinstance(summary, str) or not summary.strip():
        return "partial"
    return "complete"


def persist(wm: WorkingMemory, history: History, cancelled: bool) -> None:
    if not wm.metadata.run_id:
        wm.metadata.run_id = str(uuid4())
    history.save_run(wm, render_markdown_report(wm), outcome(wm, cancelled))
