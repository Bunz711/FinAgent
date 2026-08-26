"""
FinAgent v4.0.1 Web API Server

FastAPI server with SSE streaming for five-dimension analysis pipeline.

Start:
    python web/server.py
    # or: uvicorn web.server:app --host 0.0.0.0 --port 8899

Endpoints:
    GET /api/health                    Health check
    GET /api/analyze?stock=..          Start analysis (SSE stream)
    GET /api/stop?job_id=..            Cancel a running analysis
    GET /api/export/{markdown,excel,json}?job_id=..   Export results

安全/稳定性基线:
- /api/stop 与 /api/export/* 必须显式携带 job_id（不再 fallback 到"最新任务"）
- 可选 API_TOKEN 鉴权：设置 .env 的 API_TOKEN 后，所有 /api/* 需 ?token= 或
  Authorization: Bearer 头
- /api/analyze 并发上限 MAX_CONCURRENT_ANALYSES（默认 3）
- job 记录带 TTL 自动 GC，防止 _jobs 无限增长（内存泄漏）
- SSE 断连检测 + 单次分析流式超时看门狗，防挂起/线程泄漏
- 自定义错误事件命名为 analysis_error（避免与 EventSource 保留的 error 事件冲突）
- CORS 关闭 allow_credentials（* 来源 + Cookie 组合本就不被浏览器允许）
"""
from __future__ import annotations

import asyncio
import json
import os
import queue
import sys
import threading
import time
import uuid
from pathlib import Path

_FINAGENT_ROOT = Path(__file__).resolve().parent.parent
if str(_FINAGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(_FINAGENT_ROOT))

import tempfile

from dotenv import load_dotenv

# override=True：.env 为权威来源，覆盖系统环境变量中的残留配置
load_dotenv(dotenv_path=_FINAGENT_ROOT / ".env", override=True)

from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from src.models.analysis_context import AnalysisConfig
from src.ui.streaming import StreamEvent
from src.output.report_generator import render_markdown_report

app = FastAPI(title="FinAgent API", version="4.0.1")

# CORS：单机工具场景，允许所有来源但关闭 credentials
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ═══════════════════════════════════════════════════════════════
# 配置
# ═══════════════════════════════════════════════════════════════

# 可选 API Token：设置后所有 /api/* 请求必须携带（?token= 或 Authorization: Bearer）
API_TOKEN = os.getenv("API_TOKEN", "").strip()
# 并发分析上限：防止无限制起线程耗尽资源
MAX_CONCURRENT_ANALYSES = int(os.getenv("MAX_CONCURRENT_ANALYSES", "3"))
# job 保留时间（秒）：完成后仍可导出/查看，超时被 GC 清理
JOB_TTL_SECONDS = int(os.getenv("JOB_TTL_SECONDS", "1800"))
# 单次分析流式总时长上限（秒）：超过则强制取消，防挂起
MAX_STREAM_SECONDS = int(os.getenv("MAX_STREAM_SECONDS", "600"))

# ═══════════════════════════════════════════════════════════════
# Server State
# ═══════════════════════════════════════════════════════════════

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def _new_job() -> tuple[str, dict]:
    """Create an isolated per-analysis job (cancellation + result state)."""
    job_id = uuid.uuid4().hex[:12]
    now = time.time()
    job = {
        "cancel_event": threading.Event(),
        "result_holder": {"wm": None, "error": None},
        "report_text": None,
        "running": True,
        "created_at": now,
        "last_access": now,
    }
    with _jobs_lock:
        _gc_jobs_locked(now)
        _jobs[job_id] = job
    return job_id, job


def _gc_jobs_locked(now: float | None = None):
    """清理非运行中且超过 TTL 的 job，防止 _jobs 无限增长。"""
    if now is None:
        now = time.time()
    stale = [
        jid for jid, j in _jobs.items()
        if not j["running"] and now - j.get("last_access", 0) > JOB_TTL_SECONDS
    ]
    for jid in stale:
        del _jobs[jid]


def _get_job(job_id: str) -> dict | None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job["last_access"] = time.time()
        return job


def _running_jobs_count() -> int:
    with _jobs_lock:
        return sum(1 for j in _jobs.values() if j["running"])


def _check_auth(request: Request) -> bool:
    """未配置 API_TOKEN 时放行；配置后要求 token 匹配。"""
    if not API_TOKEN:
        return True
    token = request.query_params.get("token", "")
    if not token:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
    return token == API_TOKEN


# ═══════════════════════════════════════════════════════════════
# SSE Helpers
# ═══════════════════════════════════════════════════════════════

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _sse_event(event_type: str, payload: dict | str) -> str:
    if isinstance(payload, dict):
        payload = json.dumps(payload, ensure_ascii=False)
    return f"event: {event_type}\ndata: {payload}\n\n"


def _sse_error_response(message: str) -> StreamingResponse:
    return StreamingResponse(
        iter([_sse_event("analysis_error", {"message": message})]),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


async def _queue_to_sse(q: queue.Queue, thread: threading.Thread) -> None:
    loop = asyncio.get_running_loop()
    try:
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
    finally:
        # 无论正常结束还是客户端断开（CancelledError），都等后台线程收尾；
        # 线程为 daemon，极端情况下卡死也不会阻塞进程退出。
        try:
            await loop.run_in_executor(None, thread.join)
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════
# API: Health
# ═══════════════════════════════════════════════════════════════

@app.get("/api/health")
async def health(request: Request):
    if not _check_auth(request):
        return JSONResponse({"status": "unauthorized"}, status_code=401)
    running = _running_jobs_count()
    return {
        "status": "ok",
        "version": "4.0.1",
        "running": running > 0,
        "running_jobs": running,
    }


# ═══════════════════════════════════════════════════════════════
# API: Analyze (SSE) + Stop
# ═══════════════════════════════════════════════════════════════

@app.get("/api/stop")
async def api_stop(job_id: str | None = Query(None), request: Request = None):
    """取消指定 job 的分析（必须显式携带 job_id）。"""
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    job = _get_job(job_id) if job_id else None
    if job is None:
        return JSONResponse(
            {"error": "job 不存在或已过期，请提供有效的 job_id"}, status_code=404)
    job["cancel_event"].set()
    job["running"] = False
    return {"status": "ok", "cancelled": True, "job_id": job_id}


@app.get("/api/analyze")
async def api_analyze(
    request: Request,
    stock: str = Query(..., min_length=1, description="股票代码, 如 600519"),
    year: str | None = Query(None, description="财年, 留空自动检测"),
):
    """
    Start five-dimension analysis pipeline, push events via SSE.
    Each request gets an isolated job id for stop/export.
    """
    if not _check_auth(request):
        return _sse_error_response("未授权：缺少或错误的 API Token")

    # Validate stock code: 6 digits, must start with 0/3/6
    if not stock.isdigit() or len(stock) != 6:
        return _sse_error_response(
            f"股票代码格式错误: '{stock}'，应为 6 位数字，如 600519")
    if stock[0] not in ('0', '3', '6'):
        return _sse_error_response(
            f"股票代码 '{stock}' 不符合 A 股编码规则（需以 0/3/6 开头）")

    if not os.getenv("LLM_A_API_KEY") and not os.getenv("LLM_B_API_KEY"):
        return _sse_error_response("请先在 .env 中配置 LLM_A_API_KEY 和 LLM_B_API_KEY")

    # 并发上限：防止无限制起线程
    if _running_jobs_count() >= MAX_CONCURRENT_ANALYSES:
        return _sse_error_response(
            f"并发分析数已达上限（{MAX_CONCURRENT_ANALYSES}），请稍后重试")

    job_id, job = _new_job()

    # Run analysis in background thread
    q = queue.Queue()

    def _run():
        try:
            from src.graph import analyze_with_langgraph

            config = AnalysisConfig(
                streaming_enabled=True,
                stream_callback=lambda ev: q.put(ev),
                cancel_event=job["cancel_event"],
            )
            wm = analyze_with_langgraph(
                config=config,
                stock_code=stock,
                year=year or None,
            )
            job["result_holder"]["wm"] = wm
        except Exception as e:
            job["result_holder"]["error"] = str(e)
        finally:
            job["running"] = False
            q.put(StreamEvent(event_type="done"))

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()

    async def event_stream():
        yield _sse_event("job_id", {"job_id": job_id})
        stream_started = time.time()
        try:
            async for sse_text in _queue_to_sse(q, thread):
                yield sse_text
                # 流式超时看门狗：单次分析最多 MAX_STREAM_SECONDS，超时强制取消
                if time.time() - stream_started > MAX_STREAM_SECONDS:
                    job["cancel_event"].set()
                    yield _sse_event(
                        "analysis_error",
                        {"message": f"分析超时（>{MAX_STREAM_SECONDS}s），已强制取消"},
                    )
                    return

            error = job["result_holder"].get("error")
            if error:
                yield _sse_event("analysis_error", {"message": str(error)})
                return

            wm = job["result_holder"].get("wm")
            if wm is None:
                yield _sse_event("analysis_error", {"message": "分析未返回结果"})
                return

            if wm.errors:
                err_msg = "; ".join(wm.errors)
                if "stock" in err_msg.lower() or "code" in err_msg.lower():
                    err_msg = f"股票代码 '{stock}' 可能不存在或暂无数据。原始错误: {err_msg}"
                yield _sse_event("analysis_error", {"message": err_msg})
                return

            job["report_text"] = render_markdown_report(wm)
            yield _sse_event("report_data", wm.to_dict())
        finally:
            job["running"] = False

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


# ═══════════════════════════════════════════════════════════════
# API: History（分析历史持久化，SQLite run_store）
# ═══════════════════════════════════════════════════════════════

@app.get("/api/history")
async def api_history(
    request: Request,
    limit: int = Query(20, ge=1, le=100, description="返回最近 N 条"),
):
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    from src.utils.run_store import list_runs
    return {"runs": list_runs(limit=limit)}


@app.get("/api/history/{run_id}")
async def api_history_detail(run_id: str, request: Request = None):
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    from src.utils.run_store import get_run
    rec = get_run(run_id)
    if rec is None:
        return JSONResponse({"error": f"未找到 run_id={run_id}"}, status_code=404)
    return rec


@app.delete("/api/history/{run_id}")
async def api_history_delete(run_id: str, request: Request = None):
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    from src.utils.run_store import delete_run
    deleted = delete_run(run_id)
    if not deleted:
        return JSONResponse({"error": f"未找到 run_id={run_id}"}, status_code=404)
    return {"status": "ok", "deleted": True, "run_id": run_id}


# ═══════════════════════════════════════════════════════════════
# API: Benchmarks（行业基准管理，持久化到 data/industry_benchmarks.json）
# ═══════════════════════════════════════════════════════════════

_BENCHMARK_METRICS = ["roe", "gross_margin", "net_margin", "debt_ratio", "revenue_yoy"]


@app.get("/api/benchmarks")
async def api_benchmarks_list(request: Request):
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    from src.tools.calculator import load_benchmark_cache_info
    return {"industries": load_benchmark_cache_info()}


@app.post("/api/benchmarks/{industry}")
async def api_benchmarks_update(industry: str, request: Request):
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    raw = body.get("metrics") or {}
    metrics: dict[str, float] = {}
    for k, v in raw.items():
        if k not in _BENCHMARK_METRICS:
            continue
        if v is None or v == "":
            continue
        try:
            metrics[k] = float(v)
        except (ValueError, TypeError):
            return JSONResponse(
                {"error": f"指标 {k} 的值不是合法数字: {v}"}, status_code=400)
    if not metrics:
        return JSONResponse({"error": "没有可保存的指标"}, status_code=400)
    from src.tools.calculator import update_benchmark_config
    update_benchmark_config(industry, metrics)
    return {"status": "ok", "industry": industry, "metrics": metrics}


@app.delete("/api/benchmarks/{industry}")
async def api_benchmarks_delete(industry: str, request: Request = None):
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    from src.tools.calculator import delete_benchmark_industry
    ok = delete_benchmark_industry(industry)
    if not ok:
        return JSONResponse(
            {"error": f"行业 '{industry}' 不在基准缓存中"}, status_code=404)
    return {"status": "ok", "deleted": industry}


# ═══════════════════════════════════════════════════════════════
# API: Export（必须显式 job_id，任务过期返回 404）
# ═══════════════════════════════════════════════════════════════

def _require_finished_job(job_id: str | None) -> dict | None:
    """取已完成分析的 job；job_id 缺失/不存在/未完成时返回 None。"""
    job = _get_job(job_id) if job_id else None
    if job is None:
        return None
    if job["result_holder"]["wm"] is None:
        return None
    return job


@app.get("/api/export/excel")
async def api_export_excel(job_id: str | None = Query(None), request: Request = None):
    """Download the analysis result as an Excel 5-sheet workbook."""
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    job = _require_finished_job(job_id)
    if job is None:
        return JSONResponse(
            {"error": "job 不存在、已过期或未完成分析，请提供有效的 job_id"},
            status_code=404)
    wm = job["result_holder"]["wm"]
    from src.output.excel_exporter import generate_excel_report
    fd, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    try:
        generate_excel_report(wm, path)
        stock = wm.extracted_data.stock_code or "report"
        filename = f"FinAgent_{stock}_{wm.extracted_data.fiscal_year}.xlsx"
        return FileResponse(
            path, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=filename,
            background=BackgroundTask(lambda p=path: os.unlink(p)),
        )
    except Exception:
        os.unlink(path)
        raise


@app.get("/api/export/markdown")
async def api_export_markdown(job_id: str | None = Query(None), request: Request = None):
    """Download the analysis report as Markdown."""
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    job = _require_finished_job(job_id)
    if job is None:
        return JSONResponse(
            {"error": "job 不存在、已过期或未完成分析，请提供有效的 job_id"},
            status_code=404)
    report_text = job.get("report_text")
    if not report_text:
        return JSONResponse({"error": "该任务没有可导出的 Markdown 报告"}, status_code=400)
    wm = job["result_holder"]["wm"]
    stock = wm.extracted_data.stock_code or "report"
    filename = f"FinAgent_{stock}_{wm.extracted_data.fiscal_year}.md"
    fd, path = tempfile.mkstemp(suffix=".md")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(report_text)
    return FileResponse(
        path, media_type="text/markdown", filename=filename,
        background=BackgroundTask(lambda p=path: os.unlink(p)),
    )


@app.get("/api/export/json")
async def api_export_json(job_id: str | None = Query(None), request: Request = None):
    """Download the raw WorkingMemory as JSON."""
    if not _check_auth(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    job = _require_finished_job(job_id)
    if job is None:
        return JSONResponse(
            {"error": "job 不存在、已过期或未完成分析，请提供有效的 job_id"},
            status_code=404)
    wm = job["result_holder"]["wm"]
    stock = wm.extracted_data.stock_code or "report"
    filename = f"FinAgent_{stock}_{wm.extracted_data.fiscal_year}.json"
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(wm.to_dict(), f, ensure_ascii=False, indent=2)
    return FileResponse(
        path, media_type="application/json", filename=filename,
        background=BackgroundTask(lambda p=path: os.unlink(p)),
    )


# ═══════════════════════════════════════════════════════════════
# Static Files
# ═══════════════════════════════════════════════════════════════

_WEB_DIR = Path(__file__).resolve().parent
app.mount("/", StaticFiles(directory=str(_WEB_DIR), html=True), name="static")


# ═══════════════════════════════════════════════════════════════
# Entry Point
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8899, reload=False, log_level="info")
