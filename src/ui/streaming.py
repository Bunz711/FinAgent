"""
StreamEvent dataclass — shared between agents.py and web/server.py.
v4.0.1: thread launchers removed; web/server.py handles its own threading.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class StreamEvent:
    """A single streaming event sent from pipeline to UI."""
    event_type: str = ""      # stage_start, stage_end, token, tool_call, tool_result,
                              #   llm_text, info, error, done
    stage: str = ""           # pipeline stage name
    message: str = ""         # text content / error message / token text
    metadata: dict = field(default_factory=dict)  # arbitrary extra data
