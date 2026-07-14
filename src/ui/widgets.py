"""
Custom widgets for the Stock Agent desktop UI.

ChatDisplay: a read-only CTkTextbox that supports colored, tag-based
append operations for streaming output.  All append methods use
self.after(0, ...) for thread safety.
"""
from __future__ import annotations

import customtkinter as ctk


class ChatDisplay(ctk.CTkTextbox):
    """
    Read-only text display area with colored tags for different event types:

      - stage_header  → green bold (stage titles)
      - token         → default foreground (streaming LLM tokens)
      - tool_call     → gray (tool invocations)
      - tool_result   → dim gray (tool results)
      - error         → red
      - info          → blue
      - separator     → dim gray horizontal rule
    """

    def __init__(self, master, **kwargs):
        kwargs.setdefault("wrap", "word")
        kwargs.setdefault("state", "disabled")
        super().__init__(master, **kwargs)

        # ── Color tags ──────────────────────────────────────────────────
        self.tag_config("stage_header", foreground="#4CAF50")
        self.tag_config("token", foreground="#DCE4EE")
        self.tag_config("tool_call", foreground="#808080")
        self.tag_config("tool_result", foreground="#606060")
        self.tag_config("error", foreground="#F44336")
        self.tag_config("info", foreground="#64B5F6")
        self.tag_config("separator", foreground="#404040")

    # ── Thread-safe append helpers ──────────────────────────────────────

    def _append(self, text: str, tag: str = ""):
        """Thread-safe append: schedules the insert via tkinter after()."""
        def _do():
            self.configure(state="normal")
            if tag:
                self.insert("end", text, tag)
            else:
                self.insert("end", text)
            self.see("end")
            self.configure(state="disabled")
        self.after(0, _do)

    def add_stage_header(self, stage_label: str):
        """Add a green bold stage header with separators."""
        self._append(f"\n{'─' * 50}\n", "separator")
        self._append(f"  {stage_label}\n", "stage_header")
        self._append(f"{'─' * 50}\n", "separator")

    def add_token(self, text: str):
        """Append streaming token text."""
        self._append(text, "token")

    def add_tool_call(self, tool_name: str, args_preview: str = ""):
        """Append a tool call record in gray."""
        if args_preview:
            self._append(f"  [工具] {tool_name}({args_preview})\n", "tool_call")
        else:
            self._append(f"  [工具] {tool_name}\n", "tool_call")

    def add_tool_result(self, text: str):
        """Append a tool result in dim gray."""
        self._append(f"    → {text}\n", "tool_result")

    def add_error(self, msg: str):
        """Append a red error message."""
        self._append(f"  [错误] {msg}\n", "error")

    def add_info(self, msg: str):
        """Append a blue informational message."""
        self._append(f"  {msg}\n", "info")

    def add_llm_text(self, text: str):
        """Append a completed block of LLM text."""
        self._append(f"\n{text}\n", "token")

    def clear_all(self):
        """Clear all text (thread-safe)."""
        def _do():
            self.configure(state="normal")
            self.delete("1.0", "end")
            self.configure(state="disabled")
        self.after(0, _do)


_STAGE_LABELS = {
    "fetch": "Stage 0: 数据获取",
    "bull_r1": "Stage 1a: Bull Agent (多头分析)",
    "bear_r1": "Stage 1b: Bear Agent (空头分析)",
    "bull_r2": "Stage 2a: Bull Rebuttal (多头反驳)",
    "bear_r2": "Stage 2b: Bear Rebuttal (空头反驳)",
    "reviewer": "Stage 3: Reviewer (仲裁评审)",
    "checklist": "Stage 3.5: Checklist (质量检查)",
    "output": "Stage 4: 报告生成",
}


def stage_label(stage_id: str) -> str:
    """Return a human-readable label for a stage ID."""
    return _STAGE_LABELS.get(stage_id, stage_id)
