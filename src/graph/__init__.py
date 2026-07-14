"""
LangGraph-based multi-agent analysis pipeline.

Provides an alternative implementation to the hand-written orchestrator,
using LangGraph for state management, LangChain Tools for agent tool-calling,
and langchain-openai ChatOpenAI for LLM access.
"""
from src.graph.graph import analyze_with_langgraph, run_analysis_pipeline

__all__ = ["analyze_with_langgraph", "run_analysis_pipeline"]
