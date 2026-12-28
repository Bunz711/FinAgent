"""
FinAgent v4.0.1 Web API Server

FastAPI server with SSE streaming for five-dimension analysis pipeline.

Start:
    python web/server.py
    # or: uvicorn web.server:app --host 0.0.0.0 --port 8899

Endpoints:
    GET /api/health                    Health check
    GET /api/analyze?stock=..          Start analysis (SSE stream)
    POST /api/stop?job_id=..            Cancel a running analysis
    GET /api/export/{markdown,excel,json}?job_id=..   Export results

安全/稳定性基线:
- /api/stop 与 /api/export/* 必须显式携带 job_id（不再 fallback 到"最新任务"）
- local 模式可选 API_TOKEN 鉴权：设置 .env 的 API_TOKEN 后，所有 /api/* 需 ?token= 或
  Authorization: Bearer 头
- /api/analyze 并发上限 MAX_CONCURRENT_ANALYSES（默认 3）
- job 记录带 TTL 自动 GC，防止 _jobs 无限增长（内存泄漏）
- SSE 断连检测 + 单次分析流式超时看门狗，防挂起/线程泄漏
- 自定义错误事件命名为 analysis_error（避免与 EventSource 保留的 error 事件冲突）
- accounts 模式使用同源会话，按所有者隔离任务与历史。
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

from src.settings import WebSettings, accounts_enabled, load_environment, web_origin

load_environment()

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from starlette.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from src.application.history import configured_history
from src.application.analysis import AnalysisRequest, execute_analysis
from src.ui.streaming import StreamEvent
from src.output.report_generator import render_markdown_report

from web import auth, filings, tasks

app = FastAPI(title="FinAgent API", version="4.0.1", lifespan=tasks.lifespan)


@app.exception_handler(RequestValidationError)
async def invalid_input(request: Request, exc: RequestValidationError):
    if request.url.path == "/api/auth/login":
        return JSONResponse({"detail": "请检查用户名和密码格式"}, status_code=422)
    return await request_validation_exception_handler(request, exc)


@app.middleware("http")
async def privacy_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/") or request.url.path in {"/", "/login", "/index.html"}:
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


if accounts_enabled():
    web_origin()

_settings = WebSettings.from_env()
API_TOKEN = _settings.api_token
MAX_CONCURRENT_ANALYSES = _settings.concurrent_analyses
JOB_TTL_SECONDS = _settings.job_ttl
MAX_STREAM_SECONDS = _settings.stream_timeout

# ═══════════════════════════════════════════════════════════════
# Server State
# ═══════════════════════════════════════════════════════════════

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def _new_job(limit: int | None = None, *, owner=None) -> tuple[str, dict] | None:
    """Create an isolated per-analysis job (cancellation + result state)."""
    job_id = uuid.uuid4().hex[:12]
    now = time.time()
    job = {
        "owner": owner,
        "cancel_event": threading.Event(),
        "result_holder": {"wm": None, "error": None},
        "report_text": None,
        "running": True,
        "created_at": now,
        "last_access": now,
    }
    with _jobs_lock:
        _gc_jobs_locked(now)
        if limit is not None and sum(j["running"] for j in _jobs.values()) >= limit:
            return None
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


def _get_job(job_id: str, owner=None) -> dict | None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None and job["owner"] != owner:
            return None
        if job is not None:
            job["last_access"] = time.time()
        return job


def _running_jobs_count(owner=None) -> int:
    with _jobs_lock:
        return sum(1 for j in _jobs.values() if j["running"] and j["owner"] == owner)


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


def authorize(request: Request):
    if accounts_enabled():
        user = auth.require_session(request)
        request.state.owner = user.id
        request.state.role = user.role
        request.state.username = user.username
    else:
        if not _check_auth(request):
            raise HTTPException(401, "未授权")
        request.state.owner = None
        request.state.role = "admin"
        request.state.username = None


def require_admin(request: Request):
    if request.state.role != "admin":
        raise HTTPException(403, "需要管理员权限")


api = APIRouter(dependencies=[Depends(authorize)])


@app.get("/readyz", include_in_schema=False)
def readiness():
    """Public deployment probe. No account data or database error details."""
    if os.getenv("FINAGENT_DATABASE_URL"):
        from sqlalchemy import text
        from src.storage.postgres import get_engine
        try:
            with get_engine().connect() as db:
                db.execute(text("SELECT queue_timeout_s FROM model_policy WHERE singleton")).scalar_one()
                db.execute(text("SELECT provider_ms FROM model_calls LIMIT 0"))
                db.execute(text("SELECT reason FROM model_denials LIMIT 0"))
                db.execute(text("SELECT body FROM filing_pages LIMIT 0"))
        except Exception:
            return Response(status_code=503)
    return Response(status_code=204)


@app.get("/api/auth/mode")
def auth_mode():
    return {"accounts": accounts_enabled()}


@app.post("/api/auth/login")
def login(request: Request, body: auth.Login, response: Response):
    if not accounts_enabled():
        raise HTTPException(404)
    return auth.login(request, body, response)


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    if not accounts_enabled():
        raise HTTPException(404)
    return auth.logout(request, response)


@api.get("/api/auth/me")
def current_user(request: Request):
    return {"username":request.state.username, "role":request.state.role}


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

@api.get("/api/health")
async def health(request: Request):
    running = _running_jobs_count(request.state.owner)
    return {
        "status": "ok",
        "version": "4.0.1",
        "running": running > 0,
        "running_jobs": running,
    }


# ═══════════════════════════════════════════════════════════════
# API: Analyze (SSE) + Stop
# ═══════════════════════════════════════════════════════════════

@api.post("/api/stop")
@api.get("/api/stop")
async def api_stop(job_id: str | None = Query(None), request: Request = None):
    """取消指定 job 的分析（必须显式携带 job_id）。"""
    if request.state.owner and request.method == "GET":
        raise HTTPException(405, "请使用 POST")
    job = _get_job(job_id, request.state.owner) if job_id else None
    if job is None:
        return JSONResponse(
            {"error": "job 不存在或已过期，请提供有效的 job_id"}, status_code=404)
    with _jobs_lock:
        if not job["running"]:
            return {"status": "ok", "cancelled": False, "job_id": job_id}
        job["cancel_event"].set()
    return {"status": "ok", "cancelled": True, "job_id": job_id}


@api.get("/api/analyze")
async def api_analyze(
    request: Request,
    stock: str = Query(..., min_length=1, description="股票代码, 如 600519"),
    year: str | None = Query(None, description="财年, 留空自动检测"),
):
    """
    Start five-dimension analysis pipeline, push events via SSE.
    Each request gets an isolated job id for stop/export.
    """

    try:
        analysis = AnalysisRequest(stock_code=stock, year=year)
        analysis.validate_single_stock()
    except ValueError as exc:
        return _sse_error_response(str(exc))

    if not os.getenv("LLM_A_API_KEY") and not os.getenv("LLM_B_API_KEY"):
        return _sse_error_response("请先在 .env 中配置 LLM_A_API_KEY 和 LLM_B_API_KEY")

    # 并发上限：防止无限制起线程
    reserved = _new_job(MAX_CONCURRENT_ANALYSES, owner=request.state.owner)
    if reserved is None:
        return _sse_error_response(
            f"并发分析数已达上限（{MAX_CONCURRENT_ANALYSES}），请稍后重试")

    job_id, job = reserved

    # Run analysis in background thread
    q = queue.Queue()

    def _run():
        try:
            def forward(event: StreamEvent):
                if job["owner"] is not None and event.event_type == "error":
                    event = StreamEvent(event_type="error", message="分析环节发生错误")
                q.put(event)

            wm = execute_analysis(analysis, streaming=True, on_event=forward,
                                  cancel=job["cancel_event"],
                                  history=configured_history(job["owner"]))
            if not wm.errors and not job["cancel_event"].is_set():
                job["report_text"] = render_markdown_report(wm)
            job["result_holder"]["wm"] = wm
        except Exception as e:
            job["result_holder"]["error"] = str(e) if job["owner"] is None else "分析失败，请稍后重试"
        finally:
            with _jobs_lock:
                job["last_access"] = time.time()
                job["running"] = False
            q.put(StreamEvent(event_type="done"))

    thread = threading.Thread(target=_run, daemon=True)
    try:
        thread.start()
    except RuntimeError:
        with _jobs_lock:
            _jobs.pop(job_id, None)
        return _sse_error_response("无法启动分析任务，请稍后重试")

    async def session_active():
        if job["owner"] is None:
            return True
        user = await run_in_threadpool(auth.accounts.resolve, request.cookies.get(auth.COOKIE, ""))
        return user is not None and user.id == job["owner"]

    async def event_stream():
        yield _sse_event("job_id", {"job_id": job_id})
        stream_started = time.monotonic()
        last_check = stream_started
        async for sse_text in _queue_to_sse(q, thread):
            if time.monotonic() - last_check >= 5:
                if not await session_active():
                    yield _sse_event("analysis_error", {"message": "登录已失效，请重新登录"})
                    return
                last_check = time.monotonic()
            yield sse_text
            # 流式超时看门狗：单次分析最多 MAX_STREAM_SECONDS，超时请求取消
            if time.monotonic() - stream_started > MAX_STREAM_SECONDS and job["running"]:
                job["cancel_event"].set()
                yield _sse_event(
                    "analysis_error",
                    {"message": f"分析超时（>{MAX_STREAM_SECONDS}s），已请求取消"},
                )
                return

        if not await session_active():
            yield _sse_event("analysis_error", {"message": "登录已失效，请重新登录"})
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
            if job["owner"] is not None:
                yield _sse_event("analysis_error", {"message": "分析失败，请检查股票代码或稍后重试"})
                return
            err_msg = "; ".join(wm.errors)
            if "stock" in err_msg.lower() or "code" in err_msg.lower():
                err_msg = f"股票代码 '{stock}' 可能不存在或暂无数据。原始错误: {err_msg}"
            yield _sse_event("analysis_error", {"message": err_msg})
            return

        if job["cancel_event"].is_set():
            yield _sse_event("analysis_error", {"message": "分析已取消"})
            return
        yield _sse_event("report_data", wm.to_dict())

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


# ═══════════════════════════════════════════════════════════════
# API: History（分析历史持久化）
# ═══════════════════════════════════════════════════════════════

@api.get("/api/history")
def api_history(
    request: Request,
    limit: int = Query(20, ge=1, le=100, description="返回最近 N 条"),
):
    return {"runs": configured_history(request.state.owner).list_runs(limit=limit)}


@api.get("/api/history/{run_id}")
def api_history_detail(run_id: str, request: Request = None):
    rec = configured_history(request.state.owner).get_run(run_id)
    if rec is None:
        return JSONResponse({"error": f"未找到 run_id={run_id}"}, status_code=404)
    return rec


@api.delete("/api/history/{run_id}")
def api_history_delete(run_id: str, request: Request = None):
    deleted = configured_history(request.state.owner).delete_run(run_id)
    if not deleted:
        return JSONResponse({"error": f"未找到 run_id={run_id}"}, status_code=404)
    return {"status": "ok", "deleted": True, "run_id": run_id}


# ═══════════════════════════════════════════════════════════════
# API: Benchmarks（行业基准管理，持久化到 data/industry_benchmarks.json）
# ═══════════════════════════════════════════════════════════════

_BENCHMARK_METRICS = ["roe", "gross_margin", "net_margin", "debt_ratio", "revenue_yoy"]


@api.get("/api/benchmarks")
async def api_benchmarks_list(request: Request):
    from src.tools.calculator import load_benchmark_cache_info
    return {"industries": load_benchmark_cache_info()}


@api.post("/api/benchmarks/{industry}", dependencies=[Depends(require_admin)])
async def api_benchmarks_update(industry: str, request: Request):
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


@api.delete("/api/benchmarks/{industry}", dependencies=[Depends(require_admin)])
async def api_benchmarks_delete(industry: str, request: Request = None):
    from src.tools.calculator import delete_benchmark_industry
    ok = delete_benchmark_industry(industry)
    if not ok:
        return JSONResponse(
            {"error": f"行业 '{industry}' 不在基准缓存中"}, status_code=404)
    return {"status": "ok", "deleted": industry}


# ═══════════════════════════════════════════════════════════════
# API: Export（必须显式 job_id，任务过期返回 404）
# ═══════════════════════════════════════════════════════════════

def _require_finished_job(job_id: str | None, owner=None) -> dict | None:
    """取已完成分析的 job；job_id 缺失/不存在/未完成时返回 None。"""
    job = _get_job(job_id, owner) if job_id else None
    if job is None:
        return None
    if job["running"] or job["cancel_event"].is_set() or not job["report_text"]:
        return None
    return job


@api.get("/api/export/excel")
async def api_export_excel(job_id: str | None = Query(None), request: Request = None):
    """Download the analysis result as an Excel 5-sheet workbook."""
    job = _require_finished_job(job_id, request.state.owner)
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


@api.get("/api/export/markdown")
async def api_export_markdown(job_id: str | None = Query(None), request: Request = None):
    """Download the analysis report as Markdown."""
    job = _require_finished_job(job_id, request.state.owner)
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


@api.get("/api/export/json")
async def api_export_json(job_id: str | None = Query(None), request: Request = None):
    """Download the raw WorkingMemory as JSON."""
    job = _require_finished_job(job_id, request.state.owner)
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
api.include_router(tasks.router)
api.include_router(filings.router)
app.include_router(api)
app.mount("/css", StaticFiles(directory=_WEB_DIR / "css"), name="css")
app.mount("/js", StaticFiles(directory=_WEB_DIR / "js"), name="js")


@app.get("/")
@app.get("/index.html")
def index():
    return FileResponse(_WEB_DIR / "index.html")


@app.get("/login")
def login_page():
    return FileResponse(_WEB_DIR / "login.html", headers={"Cache-Control":"no-store"})



# ═══════════════════════════════════════════════════════════════
# Entry Point
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8899, reload=False, log_level="info")
