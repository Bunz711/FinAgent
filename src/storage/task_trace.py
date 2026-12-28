"""Read an owner-scoped snapshot without loading prompts, reports or worker hostnames."""
from collections import Counter
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.storage.dispatch import TERMINAL, wait_reason


def _ms(start, end):
    if start is None or end is None or end < start:
        return None
    return round((end - start).total_seconds() * 1000, 3)


def task_trace(engine: Engine, owner: UUID, task: UUID):
    params = {"task": task, "owner": owner}
    with engine.begin() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        row = db.execute(text("""
            SELECT t.created_at,t.status,r.id AS run_id,r.attempt_no,
                   t.available_at,t.queue_deadline_at,t.queue_expired
            FROM tasks t LEFT JOIN runs r ON r.task_id=t.id AND r.owner_id=t.owner_id
            WHERE t.id=:task AND t.owner_id=:owner
        """), params).one_or_none()
        if not row:
            return None
        reason = wait_reason(db, row)
        attempts = db.execute(text("""
            SELECT attempt_no, started_at, execution_started_at, finished_at, reserved_calls
            FROM attempts WHERE task_id=:task ORDER BY attempt_no
        """), params).all()
        events = db.execute(text("""
            SELECT seq,kind,created_at FROM events WHERE task_id=:task ORDER BY seq
        """), params).all()
        calls = [dict(item) for item in db.execute(text("""
            SELECT id AS call_id,attempt_no,stage,started_at,outcome,admission_ms,provider_ms,
                   input_tokens,output_tokens
            FROM model_calls WHERE task_id=:task AND owner_id=:owner ORDER BY started_at,id
        """), params).mappings()]
        denials = [dict(item) for item in db.execute(text("""
            SELECT attempt_no,stage,reason,admission_ms,created_at
            FROM model_denials WHERE task_id=:task ORDER BY created_at
        """), params).mappings()]

    end = None
    if row.status in TERMINAL and events and events[-1].kind == row.status:
        end = events[-1].created_at
    publication_ms = None
    timeline = []
    queued = [e.created_at for e in events if e.kind == "queued"]
    for attempt in attempts:
        i = attempt.attempt_no
        # An expired first lease can be requeued. Never collapse that gap into compute time.
        entered = row.created_at if i == 1 else None
        if i > 1 and len(queued) == len(attempts) and events[0].seq == 1:
            entered = queued[i-1]
        if row.attempt_no == i:
            publication_ms = _ms(attempt.finished_at, end)
        timeline.append({
            "attempt_no": i,
            "reserved_calls": attempt.reserved_calls,
            "unused_at_close": (max(0, attempt.reserved_calls -
                                    sum(c["attempt_no"] == i for c in calls))
                                if attempt.finished_at else None),
            "queue_ms": _ms(entered, attempt.started_at),
            "start_delay_ms": _ms(attempt.started_at, attempt.execution_started_at),
            "execution_window_ms": _ms(attempt.execution_started_at, attempt.finished_at),
        })
    known = [c for c in calls if c["input_tokens"] is not None and c["output_tokens"] is not None]
    unknown = len(calls) - len(known)
    return {
        "task_id": task, "status": row.status, "run_id": row.run_id,
        "queue_deadline_at": row.queue_deadline_at, "wait_reason": reason,
        "timeout_reason": "queue_timeout" if row.queue_expired else None,
        "created_at": row.created_at, "terminal_at": end,
        "wall_ms": _ms(row.created_at, end), "publication_ms": publication_ms,
        "attempts": timeline, "calls": calls, "denials": denials,
        "summary": {
            "admitted": len(calls), "outcomes": dict(Counter(c["outcome"] for c in calls)),
            "denied": len(denials), "unknown_usage": unknown,
            "known_tokens": sum(c["input_tokens"] + c["output_tokens"] for c in known),
            "measured_calls": sum(c["provider_ms"] is not None for c in calls),
        },
    }
