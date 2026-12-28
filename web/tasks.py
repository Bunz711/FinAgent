"""Account-scoped command API. Subscriptions never submit work."""
import asyncio
import json
import logging
from contextlib import asynccontextmanager
from io import BytesIO
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from src.application.analysis import AnalysisRequest
from src.models.working_memory import WorkingMemory
from src.settings import accounts_enabled
from src.storage.dispatch import TERMINAL, KeyConflict, QueueFull, TaskQueue
from src.storage.postgres import PostgresHistory, get_engine
from web import auth

router = APIRouter(prefix="/api/v1/tasks")


@asynccontextmanager
async def lifespan(app):
    # The web process can expire queued work even when every Worker is busy or offline.
    if not accounts_enabled():
        yield
        return
    stop = asyncio.Event()

    async def sweep():
        while not stop.is_set():
            try:
                await run_in_threadpool(lambda: TaskQueue(get_engine()).expire_queue())
            except SQLAlchemyError:
                logging.getLogger(__name__).warning("Queue deadline sweep unavailable")
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except asyncio.TimeoutError:
                pass

    job = asyncio.create_task(sweep())
    try:
        yield
    finally:
        stop.set()
        await job


class StockTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stock_code: str = Field(pattern=r"^[036][0-9]{5}$")
    question: str | None = Field(default=None, max_length=500, pattern=r"\S")
    year: str | None = Field(default=None, pattern=r"^[0-9]{4}$")


def queue_for(request: Request):
    if request.state.owner is None:
        raise HTTPException(404, "账号模式未启用")
    return TaskQueue(get_engine())


@router.post("", status_code=202)
def submit(request: Request, body: StockTask, queue: TaskQueue = Depends(queue_for),
           idempotency_key: str = Header(min_length=1, max_length=128, pattern=r"^[!-~]+$")):
    try:
        task = queue.submit(request.state.owner, idempotency_key, AnalysisRequest(**body.model_dump()))
    except QueueFull as exc:
        raise HTTPException(429, "待处理任务已达上限，请稍后重试") from exc
    except KeyConflict as exc:
        raise HTTPException(409, "同一幂等键已用于不同请求") from exc
    return {"task_id": task}


@router.get("/{task_id}")
def read(request: Request, task_id: UUID, queue: TaskQueue = Depends(queue_for)):
    result = queue.read(request.state.owner, task_id)
    if not result:
        raise HTTPException(404, "任务不存在")
    return result


@router.post("/{task_id}/cancel")
def cancel(request: Request, task_id: UUID, queue: TaskQueue = Depends(queue_for)):
    status = queue.cancel(request.state.owner, task_id)
    if not status:
        raise HTTPException(404, "任务不存在")
    return {"status": status}


def _frame(kind, data, seq=None):
    prefix = f"id: {seq}\n" if seq is not None else ""
    return f"{prefix}event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _stream(queue, owner, task, cursor, token):
    idle = 0
    queued = None
    while True:
        # Keep DB transactions short even for slow/disconnected browsers.
        user = await run_in_threadpool(auth.accounts.resolve, token)
        if not user or user.id != owner:
            yield _frame("session_expired", {})
            return
        rows = await run_in_threadpool(queue.events_after, owner, task, cursor)
        for seq, kind, payload in rows:
            if seq != cursor + 1:
                yield _frame("reset", {})
                return
            cursor = seq
            if kind in ("stage_start", "stage_end"):
                yield _frame(kind, {"stage": payload["stage"]}, seq)
            else:
                queued = kind == "queued"
                data = {"status": kind}
                if kind == "timed_out" and payload.get("reason") == "queue_timeout":
                    data["timeout_reason"] = "queue_timeout"
                yield _frame("status", data, seq)
            if kind in TERMINAL:
                return
        # Transient hints never advance Last-Event-ID or add replay noise.
        if queued is not False and idle % 3 == 0 and len(rows) < 64:
            state = await run_in_threadpool(queue.read, owner, task)
            queued = bool(state and state["status"] == "queued")
            if queued and state["last_seq"] == cursor:
                yield _frame("waiting", {"reason": state["wait_reason"],
                                         "deadline": state["queue_deadline_at"].isoformat()})
        if not rows:
            if idle % 15 == 0:
                yield ": keepalive\n\n"
            idle += 1
        if len(rows) < 64:
            await asyncio.sleep(1)


@router.get("/{task_id}/events")
def subscribe(request: Request, task_id: UUID, queue: TaskQueue = Depends(queue_for),
              after: int = Query(0, ge=0, le=2**63-1),
              last_event_id: int | None = Header(None, ge=0, le=2**63-1)):
    state = read(request, task_id, queue)
    cursor = after if last_event_id is None else last_event_id
    last = state["last_seq"] or 0
    if cursor > last:
        raise HTTPException(409, "事件游标无效，请重新获取任务状态")
    if cursor == last and state["status"] in TERMINAL:
        return Response(status_code=204)
    return StreamingResponse(
        _stream(queue, request.state.owner, task_id, cursor, request.cookies[auth.COOKIE]),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/{task_id}/export/{fmt}")
def export(request: Request, task_id: UUID, fmt: Literal["markdown", "excel", "json"],
           queue: TaskQueue = Depends(queue_for)):
    state = read(request, task_id, queue)
    if not state["run_id"]:
        raise HTTPException(404, "报告不可用")
    history = PostgresHistory(queue.engine, request.state.owner)
    run = history.get_run(str(state["run_id"]))
    if not run:
        raise HTTPException(404, "报告不可用")
    data = run["json_data"]
    if fmt == "json":
        content, mime, ext = json.dumps(data, ensure_ascii=False), "application/json", "json"
    elif fmt == "markdown":
        content, mime, ext = run["report_md"], "text/markdown", "md"
    else:
        from src.output.excel_exporter import generate_excel_report
        # Synthesis is an unstructured object in an otherwise typed dimension map.
        dims = dict(data["dimension_results"])
        synthesis = dims.pop("_synthesis", None)
        wm = TypeAdapter(WorkingMemory).validate_python(dict(data, dimension_results=dims))
        if synthesis is not None:
            wm.dimension_results["_synthesis"] = synthesis
        buffer = BytesIO()
        generate_excel_report(wm, buffer)
        content, ext = buffer.getvalue(), "xlsx"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return Response(content, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="FinAgent_{task_id}.{ext}"'
    })


@router.get("/{task_id}/trace")
def trace(request: Request, task_id: UUID, queue: TaskQueue = Depends(queue_for)):
    from src.storage.task_trace import task_trace

    result = task_trace(queue.engine, request.state.owner, task_id)
    if result is None:
        raise HTTPException(404, "任务不存在")
    return result
