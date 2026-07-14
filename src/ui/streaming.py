"""
Streaming event definitions and queue bridge for GUI integration.

Provides:
  - StreamEvent dataclass
  - run_analysis_in_thread() — runs the analysis pipeline in a background
    thread and bridges events to the UI via a thread-safe queue.
"""
from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from src.graph.agents import set_llm_config_override, set_stream_callback
from src.models.working_memory import WorkingMemory


@dataclass
class StreamEvent:
    """
    An event emitted during the analysis pipeline.

    event_type values:
      - stage_start / stage_end: pipeline stage transitions
      - token: per-token LLM output (real-time streaming)
      - tool_call: LLM requested a tool invocation
      - tool_result: tool returned a result
      - llm_text: completed non-JSON text block from LLM
      - info: informational message
      - error: error message
      - done: analysis completed (sentinel event)
    """
    event_type: str = ""
    stage: str = ""
    message: str = ""
    metadata: dict = field(default_factory=dict)


def run_analysis_in_thread(
    stock_code: str,
    year: Optional[str],
    config_a: dict[str, str],
    config_b: dict[str, str],
    pdf_path: Optional[str] = None,
) -> tuple[queue.Queue, threading.Thread, dict]:
    """
    Run the analysis pipeline in a background thread.

    Bridges events to the UI main thread via a thread-safe queue.
    The UI should poll this queue with tkinter's .after() method.

    Args:
        stock_code: A-share stock code (e.g. "600519").
        year: Fiscal year.
        config_a: {"api_key": ..., "base_url": ..., "model": ...} for Provider A.
        config_b: {"api_key": ..., "base_url": ..., "model": ...} for Provider B.
        pdf_path: Optional PDF path.

    Returns:
        (event_queue, thread, result_holder)
        result_holder is a dict with keys "wm" and "error", populated on completion.
        The thread sends a StreamEvent(event_type="done") as the last event.
    """
    from src.graph import analyze_with_langgraph

    q: queue.Queue = queue.Queue()
    result: dict[str, Any] = {"wm": None, "error": None}

    def callback(event: StreamEvent):
        q.put(event)

    def runner():
        set_stream_callback(callback)
        set_llm_config_override("A", config_a)
        set_llm_config_override("B", config_b)
        try:
            result["wm"] = analyze_with_langgraph(
                stock_code=stock_code,
                pdf_path=pdf_path,
                year=year,
            )
        except Exception as e:
            result["error"] = str(e)
        finally:
            q.put(StreamEvent(event_type="done"))
            set_stream_callback(None)

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return q, thread, result


def run_analysis_on_wm_in_thread(
    wm: WorkingMemory,
    config_a: dict[str, str],
    config_b: dict[str, str],
) -> tuple[queue.Queue, threading.Thread, dict]:
    """
    Run the analysis pipeline (skipping fetch) on an existing WorkingMemory
    in a background thread. Used by interactive mode UI.

    Returns:
        (event_queue, thread, result_holder)
    """
    from src.graph import run_analysis_pipeline

    q: queue.Queue = queue.Queue()
    result: dict[str, Any] = {"wm": None, "error": None}

    def callback(event: StreamEvent):
        q.put(event)

    def runner():
        set_stream_callback(callback)
        set_llm_config_override("A", config_a)
        set_llm_config_override("B", config_b)
        try:
            result["wm"] = run_analysis_pipeline(wm)
        except Exception as e:
            result["error"] = str(e)
        finally:
            q.put(StreamEvent(event_type="done"))
            set_stream_callback(None)

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return q, thread, result


def run_chat_in_thread(
    wm: WorkingMemory,
    user_message: str,
    chat_history: list,
    report_text: Optional[str],
    config_a: dict[str, str],
) -> tuple[queue.Queue, threading.Thread, dict]:
    """
    Run a single chat Q&A turn in a background thread with streaming.

    Sets the stream callback so the chat agent's token/tool_call events
    are routed to the queue for real-time UI display.

    Returns:
        (event_queue, thread, result_holder)
        result_holder has keys "response" and "error".
    """
    from src.graph.agents import create_llm_a, run_chat_agent, set_streaming

    q: queue.Queue = queue.Queue()
    result: dict[str, Any] = {"response": None, "error": None}

    def callback(event: StreamEvent):
        q.put(event)

    def runner():
        set_stream_callback(callback)
        set_streaming(True)
        set_llm_config_override("A", config_a)
        try:
            llm = create_llm_a()
            response = run_chat_agent(
                llm=llm,
                user_message=user_message,
                wm=wm,
                chat_history=chat_history,
                report_text=report_text,
            )
            result["response"] = response
        except Exception as e:
            result["error"] = str(e)
        finally:
            q.put(StreamEvent(event_type="done"))
            set_stream_callback(None)

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return q, thread, result
