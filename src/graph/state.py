"""
LangGraph state definitions for the multi-agent analysis pipeline.

AgentState is the top-level shared state that flows through the graph.
v4.0.1: five-dimension analysis replaces Bull/Bear debate.
"""
from __future__ import annotations

from typing import Optional, TypedDict

from langchain_core.messages import BaseMessage

from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import WorkingMemory


class AgentState(TypedDict):
    """Top-level state shared across the LangGraph pipeline."""
    stock_code: str
    pdf_path: Optional[str]
    year: Optional[str]
    wm: WorkingMemory
    messages: list[BaseMessage]
    stage: str
    errors: list[str]
    report: str
    excel_path: Optional[str]     # v4.0.1: path to generated Excel file
    config: AnalysisConfig
