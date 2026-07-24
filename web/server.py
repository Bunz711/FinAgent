"""
FinAgent v4.0 Web API Server

FastAPI server with SSE streaming for five-dimension analysis pipeline.

Start:
    python web/server.py
    # or: uvicorn web.server:app --host 0.0.0.0 --port 8899

Endpoints:
    GET /api/health           Health check
    GET /api/analyze?stock=.. Start analysis (SSE stream)
    Static files              Served from web/ directory
"""
from __future__ import annotations

import asyncio
import json
import queue
import sys
import threading
from pathlib import Path

_FINAGENT_ROOT = Path(__file__).resolve().parent.parent
if str(_FINAGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(_FINAGENT_ROOT))

import tempfile

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles

from src.models.analysis_context import AnalysisConfig
from src.ui.streaming import StreamEvent
from src.output.report_generator import render_markdown_report

# ═══════════════════════════════════════════════════════════════════
# App
# ═══════════════════════════════════════════════════════════════════

app = FastAPI(title="FinAgent API", version="4.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ═══════════════════════════════════════════════════════════════════
# Server State
# ═══════════════════════════════════════════════════════════════════

_analysis_running = False
_analysis_cancelled = threading.Event()
_analysis_result: dict = {"wm": None, "report_text": None}


def _reset_state():
    _analysis_result["wm"] = None
    _analysis_result["report_text"] = None


# ═══════════════════════════════════════════════════════════════════
# SSE Helpers
# ═══════════════════════════════════════════════════════════════════

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _sse_event(event_type: str, payload: dict | str) -> str:
    if isinstance(payload, dict):
        payload = json.dumps(payload, ensure_ascii=False)
    return f"event: {event_type}\ndata: {payload}\n\n"


async def _queue_to_sse(q: queue.Queue, thread: threading.Thread) -> None:
    loop = asyncio.get_event_loop()
    while True:
        try:
            event: StreamEvent = await loop.run_in_executor(
                None, lambda: q.get(timeout=0.1)
            )
        except queue.Empty:
            yield ": keepalive\n\n"
            continue

        yield _sse_event(event.event_type, {
            "event_type": event.event_type,
            "stage": event.stage,
            "message": event.message,
            "metadata": event.metadata,
        })

        if event.event_type == "done":
            break

    await loop.run_in_executor(None, thread.join)


# ═══════════════════════════════════════════════════════════════════
# API: Health
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/health")
async def health():
    return {"status": "ok", "version": "4.0.0", "running": _analysis_running}


# ═══════════════════════════════════════════════════════════════════
# API: Analyze (SSE)
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/stop")
async def api_stop():
    """Cancel running analysis and reset state."""
    global _analysis_running
    _analysis_running = False
    _analysis_cancelled.set()
    return {"status": "ok"}


@app.get("/api/analyze")
async def api_analyze(
    stock: str = Query(..., min_length=1, description="股票代码, 如 600519"),
    year: str | None = Query(None, description="财年, 留空自动检测"),
):
    """
    Start five-dimension analysis pipeline, push events via SSE.
    """
    global _analysis_running

    # Validate stock code: 6 digits, must start with 0/3/6
    if not stock.isdigit() or len(stock) != 6:
        return StreamingResponse(
            iter([_sse_event("error", {"message": f"股票代码格式错误: '{stock}'，应为 6 位数字，如 600519"})]),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )
    if stock[0] not in ('0', '3', '6'):
        return StreamingResponse(
            iter([_sse_event("error", {"message": f"股票代码 '{stock}' 不符合 A 股编码规则（需以 0/3/6 开头）"})]),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    if _analysis_running:
        return StreamingResponse(
            iter([_sse_event("error", {"message": "已有分析正在运行，请等待完成或点击终止"})]),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    _analysis_running = True
    _analysis_cancelled.clear()
    _reset_state()

    # Read API keys from .env (same as CLI)
    from pathlib import Path
    from dotenv import load_dotenv
    _env = Path(__file__).resolve().parent.parent / ".env"
    load_dotenv(dotenv_path=_env)
    import os as _os

    if not _os.getenv("LLM_A_API_KEY") and not _os.getenv("LLM_B_API_KEY"):
        _analysis_running = False
        return StreamingResponse(
            iter([_sse_event("error", {"message": "请先在 .env 中配置 LLM_A_API_KEY 和 LLM_B_API_KEY"})]),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    # Run analysis in background thread
    q = queue.Queue()
    result_holder: dict = {"wm": None, "error": None}

    def _run():
        try:
            from src.graph import analyze_with_langgraph
            from src.models.analysis_context import AnalysisConfig

            config = AnalysisConfig(
                streaming_enabled=True,
                stream_callback=lambda ev: q.put(ev),
                cancel_event=_analysis_cancelled,
            )
            wm = analyze_with_langgraph(
                config=config,
                stock_code=stock,
                year=year or None,
            )
            result_holder["wm"] = wm
        except Exception as e:
            result_holder["error"] = str(e)
        finally:
            q.put(StreamEvent(event_type="done"))

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()

    async def event_stream():
        try:
            async for sse_text in _queue_to_sse(q, thread):
                yield sse_text

            error = result_holder.get("error")
            if error:
                yield _sse_event("error", {"message": str(error)})
                return

            wm = result_holder.get("wm")
            if wm is None:
                yield _sse_event("error", {"message": "分析未返回结果"})
                return

            # Check for fetch errors (e.g. invalid stock code)
            if wm.errors:
                err_msg = "; ".join(wm.errors)
                # Try to give a clearer message for common akshare failures
                if "stock" in err_msg.lower() or "code" in err_msg.lower():
                    err_msg = f"股票代码 '{stock}' 可能不存在或暂无数据。原始错误: {err_msg}"
                yield _sse_event("error", {"message": err_msg})
                return

            _analysis_result["wm"] = wm
            _analysis_result["report_text"] = render_markdown_report(wm)

            wm_dict = wm.to_dict()
            yield _sse_event("report_data", wm_dict)

            from src.utils.tracer import tracer
            tracer.close()
        finally:
            global _analysis_running
            _analysis_running = False

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


# ═══════════════════════════════════════════════════════════════════
# API: Export
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/export/excel")
async def api_export_excel():
    """Download the analysis result as an Excel 5-sheet workbook."""
    wm = _analysis_result.get("wm")
    if wm is None:
        return StreamingResponse(
            iter([_sse_event("error", {"message": "请先完成分析"})]),
            media_type="text/event-stream",
        )
    from src.output.excel_exporter import generate_excel_report
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    try:
        path = generate_excel_report(wm, tmp.name)
        stock = wm.extracted_data.stock_code or "report"
        filename = f"FinAgent_{stock}_{wm.extracted_data.fiscal_year}.xlsx"
        return FileResponse(
            path, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=filename,
            background=BackgroundTask(lambda p=path: __import__('os').unlink(p)),
        )
    finally:
        tmp.close()


@app.get("/api/export/markdown")
async def api_export_markdown():
    """Download the analysis report as Markdown."""
    report_text = _analysis_result.get("report_text")
    wm = _analysis_result.get("wm")
    if not report_text or not wm:
        return StreamingResponse(
            iter([_sse_event("error", {"message": "请先完成分析"})]),
            media_type="text/event-stream",
        )
    stock = wm.extracted_data.stock_code or "report"
    filename = f"FinAgent_{stock}_{wm.extracted_data.fiscal_year}.md"
    import tempfile
    tmp = tempfile.NamedTemporaryFile(suffix=".md", delete=False, mode="w", encoding="utf-8")
    try:
        tmp.write(report_text)
        tmp.close()
        return FileResponse(
            tmp.name, media_type="text/markdown", filename=filename,
            background=BackgroundTask(lambda p=tmp.name: __import__('os').unlink(p)),
        )
    finally:
        tmp.close()


@app.get("/api/export/json")
async def api_export_json():
    """Download the raw WorkingMemory as JSON."""
    wm = _analysis_result.get("wm")
    if wm is None:
        return StreamingResponse(
            iter([_sse_event("error", {"message": "请先完成分析"})]),
            media_type="text/event-stream",
        )
    import tempfile
    tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w", encoding="utf-8")
    try:
        json.dump(wm.to_dict(), tmp, ensure_ascii=False, indent=2)
        tmp.close()
        stock = wm.extracted_data.stock_code or "report"
        filename = f"FinAgent_{stock}_{wm.extracted_data.fiscal_year}.json"
        return FileResponse(
            tmp.name, media_type="application/json", filename=filename,
            background=BackgroundTask(lambda p=tmp.name: __import__('os').unlink(p)),
        )
    finally:
        tmp.close()


# ═══════════════════════════════════════════════════════════════════
# Static Files
# ═══════════════════════════════════════════════════════════════════

_WEB_DIR = Path(__file__).resolve().parent
app.mount("/", StaticFiles(directory=str(_WEB_DIR), html=True), name="static")


# ═══════════════════════════════════════════════════════════════════
# Entry Point
# ═══════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8899, reload=False, log_level="info")
