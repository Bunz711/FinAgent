"""
Desktop GUI for the Stock Agent analysis system.

Uses customtkinter for a modern look while maintaining PyInstaller compatibility.
Layout: settings sidebar (left) | streaming output + report (right) | Q&A bar (bottom).
"""
from __future__ import annotations

import queue
import re
import threading
import tkinter.filedialog as filedialog
from pathlib import Path
from typing import Optional

import customtkinter as ctk

from src.ui.settings import load_config, save_config
from src.ui.streaming import (
    StreamEvent,
    run_analysis_in_thread,
    run_chat_in_thread,
)
from src.ui.widgets import ChatDisplay, stage_label

# ── Appearance ──────────────────────────────────────────────────────────

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

SIDEBAR_WIDTH = 300


class StockAgentApp(ctk.CTk):
    """Main application window."""

    def __init__(self):
        super().__init__()

        self.title("A股财报多Agent分析系统 v3.1")
        self.geometry("1280x820")
        self.minsize(1024, 680)

        # ── State ───────────────────────────────────────────────────────
        self._config = load_config()
        self._wm = None
        self._report_text: Optional[str] = None
        self._chat_history: list = []
        self._analysis_running = False
        self._event_queue: Optional[queue.Queue] = None
        self._bg_thread: Optional[threading.Thread] = None
        self._bg_result: dict = {}
        self._token_count = 0
        self._mode = ""  # "analysis" | "chat"
        self._chat_done = False  # True when chat response is complete
        self._json_buf = ""     # buffer to detect/suppress JSON output
        self._in_json = False

        # ── Build UI ────────────────────────────────────────────────────
        self._build_sidebar()
        self._build_main_area()
        self._build_bottom_bar()

        # ── Polling for background events ───────────────────────────────
        self._poll_events()

        # ── Save config on exit ─────────────────────────────────────────
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ══════════════════════════════════════════════════════════════════════
    # LEFT SIDEBAR
    # ══════════════════════════════════════════════════════════════════════

    def _build_sidebar(self):
        sidebar = ctk.CTkFrame(self, width=SIDEBAR_WIDTH, corner_radius=0)
        sidebar.pack(side="left", fill="y", padx=0, pady=0)
        sidebar.pack_propagate(False)

        # Title
        ctk.CTkLabel(sidebar, text="控制面板", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(16, 12))

        # ── Stock code ──────────────────────────────────────────────────
        stock_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        stock_frame.pack(fill="x", padx=12, pady=(0, 8))
        ctk.CTkLabel(stock_frame, text="股票代码", anchor="w").pack(fill="x")
        self._stock_var = ctk.StringVar(value=self._config.get("stock_code", ""))
        self._stock_entry = ctk.CTkEntry(stock_frame, textvariable=self._stock_var, height=32)
        self._stock_entry.pack(fill="x", pady=(2, 0))

        # ── Year ────────────────────────────────────────────────────────
        year_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        year_frame.pack(fill="x", padx=12, pady=(0, 8))
        ctk.CTkLabel(year_frame, text="财年（留空自动检测）", anchor="w").pack(fill="x")
        self._year_var = ctk.StringVar(value=self._config.get("year", ""))
        self._year_entry = ctk.CTkEntry(year_frame, textvariable=self._year_var, height=32)
        self._year_entry.pack(fill="x", pady=(2, 0))

        # ── PDF path + download ─────────────────────────────────────────
        ctk.CTkLabel(sidebar, text="PDF年报（可选）", anchor="w").pack(fill="x", padx=12)
        pdf_row = ctk.CTkFrame(sidebar, fg_color="transparent")
        pdf_row.pack(fill="x", padx=12, pady=(2, 2))
        self._pdf_var = ctk.StringVar()
        self._pdf_entry = ctk.CTkEntry(pdf_row, textvariable=self._pdf_var, height=32)
        self._pdf_entry.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(pdf_row, text="...", width=36, height=32, command=self._browse_pdf).pack(side="left", padx=(4, 0))

        pdf_dl_row = ctk.CTkFrame(sidebar, fg_color="transparent")
        pdf_dl_row.pack(fill="x", padx=12, pady=(0, 8))
        self._dl_pdf_btn = ctk.CTkButton(
            pdf_dl_row, text="下载年报PDF", height=28, fg_color="transparent", border_width=1,
            command=self._download_pdf,
        )
        self._dl_pdf_btn.pack(fill="x")
        self._dl_pdf_status = ctk.CTkLabel(pdf_dl_row, text="", text_color="gray", font=ctk.CTkFont(size=10))

        # ── Provider A ──────────────────────────────────────────────────
        self._build_provider_panel(sidebar, "Provider A (默认DeepSeek)", "a")

        # ── Provider B ──────────────────────────────────────────────────
        self._build_provider_panel(sidebar, "Provider B (默认GPT-4o)", "b")

        # ── Action buttons ──────────────────────────────────────────────
        btn_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        btn_frame.pack(fill="x", padx=12, pady=(16, 6))

        start_row = ctk.CTkFrame(btn_frame, fg_color="transparent")
        start_row.pack(fill="x")
        self._start_btn = ctk.CTkButton(
            start_row, text="开始分析", height=38,
            font=ctk.CTkFont(weight="bold"),
            command=self._start_analysis,
        )
        self._start_btn.pack(side="left", fill="x", expand=True)
        self._stop_btn = ctk.CTkButton(
            start_row, text="终止", width=56, height=38,
            fg_color="#8B0000", hover_color="#A00000",
            command=self._stop_analysis,
            state="disabled",
        )
        self._stop_btn.pack(side="left", padx=(4, 0))

        btn_row2 = ctk.CTkFrame(btn_frame, fg_color="transparent")
        btn_row2.pack(fill="x", pady=(4, 0))
        self._save_btn = ctk.CTkButton(
            btn_row2, text="保存报告", height=34,
            fg_color="transparent", border_width=1,
            command=self._save_report, state="disabled",
        )
        self._save_btn.pack(side="left", fill="x", expand=True)
        self._clear_btn = ctk.CTkButton(
            btn_row2, text="新建", width=56, height=34,
            fg_color="transparent", border_width=1,
            command=self._clear_all,
        )
        self._clear_btn.pack(side="left", padx=(4, 0))

        # ── Token info ──────────────────────────────────────────────────
        self._token_label = ctk.CTkLabel(
            sidebar, text="", text_color="gray",
            font=ctk.CTkFont(size=10),
        )
        self._token_label.pack(fill="x", padx=12)

        # ── Status ──────────────────────────────────────────────────────
        self._status_label = ctk.CTkLabel(
            sidebar, text="就绪", text_color="gray",
            font=ctk.CTkFont(size=11),
        )
        self._status_label.pack(side="bottom", pady=8)

    def _build_provider_panel(self, parent: ctk.CTkFrame, title: str, key: str):
        """Build a collapsible provider settings panel."""
        prov = self._config.get(f"provider_{key}", {})

        outer = ctk.CTkFrame(parent, fg_color="transparent")
        outer.pack(fill="x", padx=12, pady=(0, 4))

        # Inner frame (collapsible) — created first for lambda capture
        inner = ctk.CTkFrame(outer, fg_color="transparent")

        # Header
        collapsed = ctk.BooleanVar(value=True)
        header = ctk.CTkFrame(outer, fg_color="transparent")
        header.pack(fill="x")

        arrow_btn = ctk.CTkButton(
            header, text="▶", width=24, height=24,
            fg_color="transparent", text_color="gray",
        )
        arrow_btn.configure(
            command=lambda btn=arrow_btn, var=collapsed, frm=inner: self._toggle_provider(frm, btn, var),
        )
        arrow_btn.pack(side="left")
        ctk.CTkLabel(header, text=title, font=ctk.CTkFont(size=12), text_color="gray").pack(side="left")

        # Fields
        ctk.CTkLabel(inner, text="API Key", anchor="w", font=ctk.CTkFont(size=11)).pack(fill="x", pady=(4, 0))
        api_key_var = ctk.StringVar(value=prov.get("api_key", ""))
        ctk.CTkEntry(inner, textvariable=api_key_var, height=28, show="*").pack(fill="x", pady=(0, 4))

        ctk.CTkLabel(inner, text="Base URL", anchor="w", font=ctk.CTkFont(size=11)).pack(fill="x")
        url_var = ctk.StringVar(value=prov.get("base_url", ""))
        ctk.CTkEntry(inner, textvariable=url_var, height=28).pack(fill="x", pady=(0, 4))

        ctk.CTkLabel(inner, text="Model", anchor="w", font=ctk.CTkFont(size=11)).pack(fill="x")
        model_var = ctk.StringVar(value=prov.get("model", ""))
        ctk.CTkEntry(inner, textvariable=model_var, height=28).pack(fill="x")

        setattr(self, f"_p{key}_api_key", api_key_var)
        setattr(self, f"_p{key}_base_url", url_var)
        setattr(self, f"_p{key}_model", model_var)

    def _toggle_provider(self, inner: ctk.CTkFrame, arrow_btn: ctk.CTkButton, collapsed: ctk.BooleanVar):
        if collapsed.get():
            inner.pack(fill="x")
            arrow_btn.configure(text="▼")
            collapsed.set(False)
        else:
            inner.pack_forget()
            arrow_btn.configure(text="▶")
            collapsed.set(True)

    def _get_provider_config(self, key: str) -> dict:
        return {
            "api_key": getattr(self, f"_p{key}_api_key").get().strip(),
            "base_url": getattr(self, f"_p{key}_base_url").get().strip(),
            "model": getattr(self, f"_p{key}_model").get().strip(),
        }

    # ══════════════════════════════════════════════════════════════════════
    # MAIN AREA (streaming chat + report)
    # ══════════════════════════════════════════════════════════════════════

    def _build_main_area(self):
        main = ctk.CTkFrame(self, corner_radius=0, fg_color="#1a1a2e")
        main.pack(side="top", fill="both", expand=True, padx=0, pady=0)

        # ── Upper: streaming chat output ────────────────────────────────
        ctk.CTkLabel(main, text="对话与分析输出", anchor="w",
                     font=ctk.CTkFont(size=11), text_color="gray").pack(fill="x", padx=12, pady=(8, 2))
        self._chat_display = ChatDisplay(main, height=300)
        self._chat_display.pack(fill="both", expand=True, padx=12, pady=(0, 4))

        # ── Lower: Markdown report ──────────────────────────────────────
        ctk.CTkLabel(main, text="最终报告", anchor="w",
                     font=ctk.CTkFont(size=11), text_color="gray").pack(fill="x", padx=12, pady=(4, 2))
        self._report_display = ctk.CTkTextbox(main, height=200, wrap="word", state="disabled")
        self._report_display.pack(fill="both", expand=True, padx=12, pady=(0, 4))
        self._report_display.configure(font=ctk.CTkFont(family="Consolas", size=12))

    # ══════════════════════════════════════════════════════════════════════
    # BOTTOM BAR (Q&A)
    # ══════════════════════════════════════════════════════════════════════

    def _build_bottom_bar(self):
        bar = ctk.CTkFrame(self, height=40, corner_radius=0)
        bar.pack(side="bottom", fill="x", padx=0, pady=0)

        self._qa_var = ctk.StringVar()
        self._qa_entry = ctk.CTkEntry(bar, textvariable=self._qa_var, height=34, placeholder_text="输入问题对报告进行追问...")
        self._qa_entry.pack(side="left", fill="x", expand=True, padx=(12, 8), pady=4)
        self._qa_entry.configure(state="disabled")

        self._qa_btn = ctk.CTkButton(
            bar, text="发送", width=72, height=34,
            command=self._send_question, state="disabled",
        )
        self._qa_btn.pack(side="right", padx=(0, 12), pady=4)

        self._qa_entry.bind("<Return>", lambda e: self._send_question())

    # ══════════════════════════════════════════════════════════════════════
    # UNIFIED EVENT POLLING
    # ══════════════════════════════════════════════════════════════════════

    def _poll_events(self):
        """Poll the shared event queue and update the UI on the main thread."""
        q = self._event_queue
        if q is not None:
            try:
                while True:
                    event: StreamEvent = q.get_nowait()
                    self._handle_event(event)
            except queue.Empty:
                pass

        self.after(80, self._poll_events)

    def _handle_event(self, event: StreamEvent):
        et = event.event_type

        if et == "stage_start":
            self._json_buf = ""
            self._in_json = False
            self._chat_display.add_stage_header(stage_label(event.stage))
            self._status_label.configure(text=f"运行中: {stage_label(event.stage)}")

        elif et == "stage_end":
            pass

        elif et == "token":
            msg = event.message
            self._json_buf += msg
            if not self._in_json:
                stripped = self._json_buf.lstrip()
                if stripped.startswith("{") or stripped.startswith("["):
                    self._in_json = True
                    self._chat_display.add_info("  [生成结构化分析...]")
            if not self._in_json:
                self._chat_display.add_token(msg)
            self._token_count += 1
            if self._token_count % 50 == 0:
                self._token_label.configure(text=f"token: {self._token_count}")

        elif et == "tool_call":
            self._json_buf = ""
            self._in_json = False
            name = event.metadata.get("name", "?")
            args = event.metadata.get("args", {})
            if name == "validate_financial_number_tool":
                preview = f"field={args.get('field_path', '?')}, value={args.get('claimed_value', '?')}"
            elif name == "calculate_growth_tool":
                preview = f"{args.get('current_value', '?')} vs {args.get('previous_value', '?')}"
            else:
                preview = ", ".join(f"{k}={v}" for k, v in list(args.items())[:3])
            self._chat_display.add_tool_call(name, preview)

        elif et == "tool_result":
            pass

        elif et == "llm_text":
            if event.message.strip().startswith("{") or event.message.strip().startswith("["):
                self._show_parsed_output(event.message)
            else:
                self._chat_display.add_llm_text(event.message)
            self._json_buf = ""
            self._in_json = False

        elif et == "info":
            self._json_buf = ""
            self._in_json = False
            self._chat_display.add_info(event.message)

        elif et == "error":
            self._chat_display.add_error(event.message)

        elif et == "done":
            if self._mode == "analysis":
                self._on_analysis_done()
            elif self._mode == "chat":
                self._on_chat_done()

    # ══════════════════════════════════════════════════════════════════════
    # ANALYSIS FLOW
    # ══════════════════════════════════════════════════════════════════════

    def _start_analysis(self):
        stock_code = self._stock_var.get().strip()
        if not stock_code and not self._pdf_var.get().strip():
            self._status_label.configure(text="请输入股票代码或选择PDF", text_color="red")
            return

        config_a = self._get_provider_config("a")
        config_b = self._get_provider_config("b")
        if not config_a["api_key"] and not config_b["api_key"]:
            self._status_label.configure(text="请至少配置一个 Provider 的 API Key", text_color="red")
            return

        self._mode = "analysis"
        self._token_count = 0
        self._analysis_running = True
        self._chat_done = False
        self._wm = None
        self._report_text = None
        self._chat_history = []

        self._start_btn.configure(state="disabled", text="分析中...")
        self._stop_btn.configure(state="normal")
        self._save_btn.configure(state="disabled")
        self._clear_btn.configure(state="disabled")
        self._dl_pdf_btn.configure(state="disabled")
        self._qa_entry.configure(state="disabled")
        self._qa_btn.configure(state="disabled")

        self._chat_display.clear_all()
        self._report_display.configure(state="normal")
        self._report_display.delete("1.0", "end")
        self._report_display.configure(state="disabled")

        self._status_label.configure(text="正在启动分析...", text_color="white")
        self._token_label.configure(text="")

        stock_code = stock_code or None
        year = self._year_var.get().strip() or None
        pdf_path = self._pdf_var.get().strip() or None

        q, thread, result = run_analysis_in_thread(stock_code, year, config_a, config_b, pdf_path)
        self._event_queue = q
        self._bg_thread = thread
        self._bg_result = result

    def _stop_analysis(self):
        """Request analysis termination and reset UI."""
        self._analysis_running = False
        self._mode = ""
        self._event_queue = None

        self._start_btn.configure(state="normal", text="开始分析")
        self._stop_btn.configure(state="disabled")
        self._save_btn.configure(state="normal")
        self._clear_btn.configure(state="normal")
        self._dl_pdf_btn.configure(state="normal")
        self._qa_entry.configure(state="normal")
        self._qa_btn.configure(state="normal")
        self._status_label.configure(text="已终止", text_color="gray")
        self._token_label.configure(text="")
        self._chat_display.add_info("[用户终止]")

    def _on_analysis_done(self):
        self._analysis_running = False
        self._event_queue = None
        self._mode = ""

        wm = self._bg_result.get("wm")
        error = self._bg_result.get("error")

        if error:
            self._chat_display.add_error(f"分析失败: {error}")
            self._status_label.configure(text="分析失败", text_color="red")
        elif wm and wm.errors:
            self._chat_display.add_error(f"分析出错: {'; '.join(wm.errors)}")
            self._status_label.configure(text="数据获取失败", text_color="red")
        elif wm:
            self._wm = wm
            from src.output.report_generator import render_markdown_report
            report = render_markdown_report(wm)
            self._report_text = report

            # Display with markdown rendering
            self._render_markdown_report(report)

            elapsed = wm.elapsed_seconds
            tokens = wm.total_tokens
            self._status_label.configure(
                text=f"完成 | {elapsed:.0f}s | {tokens} tokens",
                text_color="#4CAF50",
            )
            self._chat_display.add_info(f"\n分析完成！耗时 {elapsed:.1f}s，共用 {tokens} tokens")

        self._start_btn.configure(state="normal", text="开始分析")
        self._stop_btn.configure(state="disabled")
        self._save_btn.configure(state="normal")
        self._clear_btn.configure(state="normal")
        self._dl_pdf_btn.configure(state="normal")
        self._qa_entry.configure(state="normal")
        self._qa_btn.configure(state="normal")
        self._token_label.configure(text="")

    # ══════════════════════════════════════════════════════════════════════
    # Q&A FLOW
    # ══════════════════════════════════════════════════════════════════════

    def _send_question(self):
        if self._analysis_running or self._mode == "chat":
            return

        question = self._qa_var.get().strip()
        if not question:
            return
        if self._wm is None:
            self._status_label.configure(text="请先完成分析", text_color="red")
            return

        self._mode = "chat"
        self._chat_done = False
        self._qa_var.set("")
        self._qa_entry.configure(state="disabled")
        self._qa_btn.configure(state="disabled", text="思考中...")

        # Show user question in chat
        self._chat_display._append(f"\n┌─ 用户提问 ─────────────────────────────────────\n", "separator")
        self._chat_display._append(f"  Q: {question}\n", "info")
        self._chat_display._append(f"└{'─' * 48}\n", "separator")

        config_a = self._get_provider_config("a")
        q, thread, result = run_chat_in_thread(
            self._wm, question, self._chat_history, self._report_text, config_a,
        )

        self._event_queue = q
        self._bg_thread = thread
        self._bg_result = result
        self._qa_last_question = question

    def _on_chat_done(self):
        self._mode = ""
        self._event_queue = None

        response = self._bg_result.get("response", "")
        error = self._bg_result.get("error", "")

        if error:
            self._chat_display.add_error(f"问答失败: {error}")
        elif response:
            self._chat_display._append(f"\n┌─ 助手回答 ─────────────────────────────────────\n", "separator")
            self._chat_display.add_llm_text(response)
            self._chat_display._append(f"└{'─' * 48}\n\n", "separator")
            self._chat_history.append({"role": "user", "content": self._qa_last_question})
            self._chat_history.append({"role": "assistant", "content": response})

        self._qa_entry.configure(state="normal")
        self._qa_btn.configure(state="normal", text="发送")
        self._qa_entry.focus_set()

    # ══════════════════════════════════════════════════════════════════════
    # MARKDOWN RENDERING
    # ══════════════════════════════════════════════════════════════════════

    def _show_parsed_output(self, text: str):
        """Parse JSON LLM output and display only claim / evidence / verification_note."""
        import json as _json
        try:
            data = _json.loads(text)
        except (_json.JSONDecodeError, ValueError):
            return  # not valid JSON, skip

        args = data.get("arguments", [])
        if args:
            who = "Bull" if self._mode == "analysis" else "Agent"
            self._chat_display.add_info(f"\n  [{who} 论点]")
            for a in args:
                claim = a.get("claim", "")
                evidence = a.get("evidence", "")
                if claim:
                    self._chat_display._append(f"    • {claim}\n", "token")
                if evidence:
                    self._chat_display._append(f"      证据: {evidence}\n", "info")
            overall = data.get("overall_sentiment", "")
            if overall:
                self._chat_display.add_info(f"  整体判断: {overall}")

        verified = data.get("verified_arguments", [])
        rejected = data.get("rejected_arguments", [])
        if verified or rejected:
            self._chat_display.add_info(f"\n  [Reviewer 仲裁]")
            for v in verified:
                note = v.get("verification_note", "")
                if note:
                    self._chat_display._append(f"    ✓ {note}\n", "info")
            for r in rejected:
                reason = r.get("reason", "")
                if reason:
                    self._chat_display._append(f"    ✗ {reason}\n", "error")

        core = data.get("core_insight", "")
        if core:
            self._chat_display.add_info(f"\n  [核心洞察]")
            self._chat_display._append(f"    {core}\n", "token")

        risks = data.get("risk_flags", [])
        if risks:
            self._chat_display.add_info(f"\n  [风险标记]")
            for r in risks:
                self._chat_display._append(f"    ⚠ {r}\n", "error")

    def _render_markdown_report(self, md_text: str):
        """Render markdown text with basic formatting in the report CTkTextbox."""
        tb = self._report_display
        tb.configure(state="normal")
        tb.delete("1.0", "end")

        # Configure tags
        tb.tag_config("h1", foreground="#4CAF50")
        tb.tag_config("h2", foreground="#66BB6A")
        tb.tag_config("h3", foreground="#81C784")
        tb.tag_config("bold", foreground="#DCE4EE")
        tb.tag_config("italic", foreground="#DCE4EE")
        tb.tag_config("code", foreground="#FFCC80")
        tb.tag_config("list_item", lmargin1=20, lmargin2=35)
        tb.tag_config("hr", foreground="#404040")

        for line in md_text.split("\n"):
            stripped = line.strip()

            # Blank line → spacing
            if not stripped:
                tb.insert("end", "\n")
                continue

            # Horizontal rule
            if stripped in ("---", "***", "___"):
                tb.insert("end", "─" * 60 + "\n", "hr")
                continue

            # Headers
            if stripped.startswith("# ") and not stripped.startswith("## "):
                tb.insert("end", stripped[2:] + "\n", "h1")
            elif stripped.startswith("## ") and not stripped.startswith("### "):
                tb.insert("end", stripped[3:] + "\n", "h2")
            elif stripped.startswith("### "):
                tb.insert("end", stripped[4:] + "\n", "h3")

            # Unordered list
            elif re.match(r"^[\-\*]\s+", stripped):
                text = re.sub(r"^[\-\*]\s+", "  • ", stripped)
                self._insert_formatted_line(tb, text, base_tag="list_item")

            # Ordered list
            elif re.match(r"^\d+\.\s+", stripped):
                self._insert_formatted_line(tb, stripped, base_tag="list_item")

            # Code block
            elif stripped.startswith("```"):
                tb.insert("end", "\n")
                continue  # Just skip code fences, treat content as code

            # Regular paragraph with inline formatting
            else:
                self._insert_formatted_line(tb, stripped)

        tb.configure(state="disabled")

    def _insert_formatted_line(self, tb, text: str, base_tag: str = ""):
        """Insert a line with inline **bold**, *italic*, and `code` formatting."""
        tags = [base_tag] if base_tag else []
        i = 0
        last_end = 0
        parts = []

        while i < len(text):
            # Bold **...**
            if text[i:i + 2] == "**":
                if last_end < i:
                    parts.append((text[last_end:i], list(tags)))
                start = i + 2
                end = text.find("**", start)
                if end != -1:
                    parts.append((text[start:end], list(tags) + ["bold"]))
                    i = end + 2
                    last_end = i
                else:
                    i += 2
                continue

            # Inline code `...`
            if text[i] == "`":
                if last_end < i:
                    parts.append((text[last_end:i], list(tags)))
                start = i + 1
                end = text.find("`", start)
                if end != -1:
                    parts.append((text[start:end], list(tags) + ["code"]))
                    i = end + 1
                    last_end = i
                else:
                    i += 1
                continue

            # Italic *...*
            if text[i] == "*" and text[i:i + 2] != "**":
                if last_end < i:
                    parts.append((text[last_end:i], list(tags)))
                start = i + 1
                end = text.find("*", start)
                if end != -1:
                    parts.append((text[start:end], list(tags) + ["italic"]))
                    i = end + 1
                    last_end = i
                else:
                    i += 1
                continue

            i += 1

        if last_end < len(text):
            parts.append((text[last_end:], list(tags)))

        for part_text, part_tags in parts:
            if part_tags:
                tb.insert("end", part_text, tuple(part_tags))
            else:
                tb.insert("end", part_text)
        tb.insert("end", "\n")

    # ══════════════════════════════════════════════════════════════════════
    # ACTIONS
    # ══════════════════════════════════════════════════════════════════════

    def _browse_pdf(self):
        path = filedialog.askopenfilename(
            title="选择年报PDF",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
        )
        if path:
            self._pdf_var.set(path)

    def _download_pdf(self):
        stock_code = self._stock_var.get().strip()
        if not stock_code:
            self._status_label.configure(text="请先输入股票代码", text_color="red")
            return

        year = self._year_var.get().strip() or None
        self._dl_pdf_status.pack(fill="x", padx=0, pady=(2, 0))
        self._dl_pdf_status.configure(text="下载中...", text_color="white")
        self._dl_pdf_btn.configure(state="disabled")

        def _bg():
            try:
                from src.utils.pdf_downloader import download_annual_report
                pdf_path = download_annual_report(stock_code=stock_code, year=year)
                self.after(0, lambda: self._dl_pdf_status.configure(
                    text=f"已下载: {pdf_path}", text_color="#4CAF50"))
                self.after(0, lambda p=pdf_path: self._pdf_var.set(p))
            except Exception as e:
                self.after(0, lambda: self._dl_pdf_status.configure(
                    text=f"下载失败: {e}", text_color="red"))
            finally:
                self.after(0, lambda: self._dl_pdf_btn.configure(state="normal"))

        threading.Thread(target=_bg, daemon=True).start()

    def _save_report(self):
        if not self._report_text:
            return
        # Build default filename from stock code and year
        stock = self._stock_var.get().strip() or "report"
        year = self._year_var.get().strip()
        default_name = f"{stock}_{year}_analysis.md" if year else f"{stock}_analysis.md"

        # Default to last save dir or home
        initial_dir = self._config.get("last_save_dir", "")
        if initial_dir:
            initial_file = str(Path(initial_dir) / default_name)
        else:
            initial_file = str(Path.home() / default_name)

        path = filedialog.asksaveasfilename(
            title="保存报告",
            initialfile=initial_file,
            defaultextension=".md",
            filetypes=[("Markdown files", "*.md"), ("Text files", "*.txt"), ("All files", "*.*")],
        )
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(self._report_text)
                # Remember save dir
                self._config["last_save_dir"] = str(Path(path).parent)
                save_config(self._config)
                self._status_label.configure(text=f"报告已保存", text_color="#4CAF50")
            except OSError as e:
                self._chat_display.add_error(f"保存失败: {e}")

    def _clear_all(self):
        """Reset everything for a new stock analysis."""
        self._wm = None
        self._report_text = None
        self._chat_history = []
        self._token_count = 0
        self._analysis_running = False
        self._mode = ""
        self._event_queue = None
        self._bg_thread = None
        self._bg_result = {}

        self._chat_display.clear_all()
        self._report_display.configure(state="normal")
        self._report_display.delete("1.0", "end")
        self._report_display.configure(state="disabled")
        self._qa_entry.configure(state="disabled")
        self._qa_var.set("")
        self._qa_btn.configure(state="disabled")
        self._save_btn.configure(state="disabled")
        self._start_btn.configure(state="normal", text="开始分析")
        self._stop_btn.configure(state="disabled")
        self._clear_btn.configure(state="normal")
        self._dl_pdf_btn.configure(state="normal")
        self._status_label.configure(text="就绪", text_color="gray")
        self._token_label.configure(text="")

    def _on_close(self):
        from src.utils.tracer import tracer
        tracer.close()
        self._config["stock_code"] = self._stock_var.get().strip()
        self._config["year"] = self._year_var.get().strip()
        self._config["provider_a"] = self._get_provider_config("a")
        self._config["provider_b"] = self._get_provider_config("b")
        save_config(self._config)
        self.destroy()


def launch_ui():
    """Entry point for launching the desktop GUI."""
    app = StockAgentApp()
    app.mainloop()


if __name__ == "__main__":
    launch_ui()
