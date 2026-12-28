"""Durable task transitions. All writers lock the task before its attempt and events."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.application.analysis import AnalysisRequest
from src.storage.model_limits import rpm_capacity

LIMIT = 3
LEASE_SECONDS = 30
STAGES = frozenset({
    "fetch", "planner", "data_quality", "dimensions", "growth", "profitability", "financial_health",
    "operational_efficiency", "valuation", "fact_check", "synthesis", "output",
})
TERMINAL = frozenset({"completed", "partial", "insufficient", "failed", "timed_out", "cancelled"})


class QueueFull(Exception):
    pass


class KeyConflict(Exception):
    pass


@dataclass(frozen=True)
class Claim:
    task: UUID
    attempt: int
    request: AnalysisRequest
    owner: UUID

    def params(self):
        return {"id": self.task, "n": self.attempt}


def _event(db, task, status, payload=None):
    db.execute(text("""
        INSERT INTO events(task_id,seq,kind,payload)
        SELECT :id,coalesce(max(seq),0)+1,:status,:payload FROM events WHERE task_id=:id
    """), {"id": task, "status": status, "payload": Jsonb(payload or {})})


def _transition(db, task, status):
    db.execute(text("UPDATE tasks SET status=:status WHERE id=:id"), {"id": task, "status": status})
    _event(db, task, status)


def _reserve_size(policy):
    return min(policy.reserve_calls, policy.rpm, policy.calls_per_analysis)


def _quota_wait(db, policy, now):
    reserve = _reserve_size(policy)
    if reserve:
        if policy.blocked_until and policy.blocked_until > now:
            return "cooldown"
        if rpm_capacity(db, policy, now) < reserve:
            return "rpm"
    return None


def wait_reason(db, row):
    """Read-only estimate in the caller's consistent snapshot, never an admission."""
    if row.status != "queued":
        return None
    now = db.scalar(text("SELECT statement_timestamp()"))
    if row.queue_deadline_at <= now:
        return "deadline"
    if row.available_at > now:
        return "scheduled"
    if db.scalar(text("SELECT count(*) FROM attempts WHERE finished_at IS NULL")) >= LIMIT:
        return "concurrency"
    policy = db.execute(text("SELECT * FROM model_policy")).one()
    return _quota_wait(db, policy, now) or "worker"


def _expire_queue(db):
    # Bounded batch. The task lock serializes cancel, claim and terminal event insertion.
    rows = db.execute(text("""
        WITH due AS (
            SELECT id FROM tasks WHERE status='queued' AND queue_deadline_at<=statement_timestamp()
            ORDER BY queue_deadline_at,id LIMIT 128 FOR UPDATE SKIP LOCKED
        )
        UPDATE tasks t SET status='timed_out',queue_expired=true
        FROM due WHERE t.id=due.id RETURNING t.id
    """)).all()
    for row in rows:
        _event(db, row.id, "timed_out", {"reason": "queue_timeout"})
    return len(rows)


class TaskQueue:
    def __init__(self, engine: Engine):
        self.engine = engine

    def submit(self, owner: UUID, key: str, request: AnalysisRequest) -> UUID:
        request.validate_single_stock()
        if request.pdf_path or not request.stock_code or not key.strip() or len(key) > 128:
            raise ValueError("Expected stock analysis and a nonempty idempotency key")
        data = {"stock_code": request.stock_code, "year": request.year or None}
        if request.question:
            data["question"] = request.question
        params = dict(owner=owner, key=key, data=Jsonb(data), id=uuid4())
        with self.engine.begin() as db:
            # Serialize only submissions. Retries of an accepted key bypass both limits.
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            db.execute(text("SELECT pg_advisory_xact_lock(71401, 2)"))
            row = db.execute(text("""
                SELECT id,request FROM tasks WHERE owner_id=:owner AND idempotency_key=:key
            """), params).one_or_none()
            if row:
                if row.request != data:
                    raise KeyConflict
                return row.id
            policy = db.execute(text("SELECT * FROM model_policy")).one()
            total, mine = db.execute(text("""
                SELECT count(*),count(*) FILTER (WHERE owner_id=:owner)
                FROM tasks WHERE status IN ('queued','running','cancelling')
            """), params).one()
            if total >= policy.pending_limit or mine >= policy.owner_pending_limit:
                raise QueueFull
            db.execute(text("""
                INSERT INTO tasks(id,owner_id,idempotency_key,request,status,queue_deadline_at)
                VALUES (:id,:owner,:key,:data,'queued',clock_timestamp()+make_interval(secs => :ttl))
            """), dict(**params, ttl=policy.queue_timeout_s))
            _event(db, params["id"], "queued")
            return params["id"]

    def expire_queue(self):
        with self.engine.begin() as db:
            return _expire_queue(db)

    def read(self, owner, task):
        with self.engine.begin() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            row = db.execute(text("""
                SELECT t.id,t.status,t.created_at,r.id AS run_id,t.queue_deadline_at,t.available_at,
                       CASE WHEN t.queue_expired THEN 'queue_timeout' END AS timeout_reason,
                       (SELECT max(seq) FROM events WHERE task_id=t.id) AS last_seq
                FROM tasks t LEFT JOIN runs r ON r.task_id=t.id
                WHERE t.id=:id AND t.owner_id=:owner
            """), dict(id=task, owner=owner)).mappings().one_or_none()
            if not row:
                return None
            result = dict(row, wait_reason=wait_reason(db, row))
            del result["available_at"]
            return result

    def progress(self, claim: Claim, event):
        # Never persist model output, raw errors, tool arguments or arbitrary metadata.
        if event.event_type not in ("stage_start", "stage_end") or event.stage not in STAGES:
            return
        with self.engine.begin() as db:
            if db.scalar(text("""
                SELECT true FROM tasks t JOIN attempts a ON a.task_id=t.id
                WHERE t.id=:id AND t.owner_id=:owner AND t.status='running'
                  AND a.attempt_no=:n AND a.execution_started_at IS NOT NULL
                  AND a.finished_at IS NULL AND a.lease_until>clock_timestamp()
                FOR UPDATE OF t
            """), dict(**claim.params(), owner=claim.owner)):
                _event(db, claim.task, event.event_type, {"stage": event.stage})

    def events_after(self, owner, task, cursor):
        with self.engine.connect() as db:
            return db.execute(text("""
                SELECT e.seq,e.kind,e.payload FROM events e JOIN tasks t ON t.id=e.task_id
                WHERE t.owner_id=:owner AND t.id=:task AND e.seq>:cursor
                ORDER BY e.seq LIMIT 64
            """), dict(owner=owner, task=task, cursor=cursor)).all()

    def cancel(self, owner, task):
        with self.engine.begin() as db:
            status = db.scalar(text("""
                SELECT status FROM tasks WHERE owner_id=:owner AND id=:id FOR UPDATE
            """), dict(owner=owner, id=task))
            if status in ("queued", "running"):
                status = "cancelled" if status == "queued" else "cancelling"
                _transition(db, task, status)
            return status

    def claim(self, worker: str) -> Claim | None:
        with self.engine.begin() as db:
            # Serialize ONLY admission. READ COMMITTED refreshes the next statement's snapshot.
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            db.execute(text("SELECT pg_advisory_xact_lock(71401, 1)"))
            # Policy before task locks, the same order as per-call admission.
            policy = db.execute(text("SELECT * FROM model_policy FOR UPDATE")).one()
            expired = db.execute(text("""
                SELECT t.id,t.status,a.attempt_no
                FROM attempts a JOIN tasks t ON t.id=a.task_id
                WHERE a.finished_at IS NULL AND a.lease_until<=clock_timestamp()
                FOR UPDATE OF t SKIP LOCKED
            """)).all()
            for row in expired:
                # Recheck after taking the task lock in case a heartbeat just committed.
                closed = db.execute(text("""
                    UPDATE attempts SET finished_at=clock_timestamp()
                    WHERE task_id=:id AND attempt_no=:n AND finished_at IS NULL
                      AND lease_until<=clock_timestamp() RETURNING execution_started_at
                """), dict(id=row.id, n=row.attempt_no)).one_or_none()
                if closed is None:
                    continue
                status = "timed_out"
                if row.status == "cancelling":
                    status = "cancelled"
                elif closed.execution_started_at is None and row.attempt_no == 1:
                    status = "queued"
                _transition(db, row.id, status)

            _expire_queue(db)
            if db.scalar(text("SELECT count(*) FROM attempts WHERE finished_at IS NULL")) >= LIMIT:
                return None
            row = db.execute(text("""
                SELECT t.id,t.request,t.owner_id
                FROM tasks t JOIN users u ON u.id=t.owner_id
                WHERE t.status='queued' AND t.available_at<=now()
                  AND t.queue_deadline_at>statement_timestamp()
                ORDER BY CASE WHEN :fair THEN u.last_dispatch_turn END NULLS FIRST,
                         t.available_at,t.created_at,t.id
                LIMIT 1 FOR UPDATE OF t SKIP LOCKED
            """), {"fair": policy.fair_dispatch}).one_or_none()
            if not row:
                return None
            reserve = _reserve_size(policy)
            if _quota_wait(db, policy, db.scalar(text("SELECT clock_timestamp()"))):
                return None
            n = db.scalar(text("""
                INSERT INTO attempts(task_id,attempt_no,worker,lease_until,reserved_calls)
                SELECT :id,coalesce(max(attempt_no),0)+1,:worker,
                       clock_timestamp()+make_interval(secs => :ttl),:reserve
                FROM attempts WHERE task_id=:id
                HAVING clock_timestamp() < (SELECT queue_deadline_at FROM tasks WHERE id=:id)
                RETURNING attempt_no
            """), dict(id=row.id, worker=worker, ttl=LEASE_SECONDS, reserve=reserve))
            if n is None:
                return None
            if policy.fair_dispatch:
                db.execute(text("""
                    UPDATE users SET last_dispatch_turn=nextval('dispatch_turn') WHERE id=:owner
                """), {"owner": row.owner_id})
            _transition(db, row.id, "running")
            return Claim(row.id, n, AnalysisRequest(**row.request), row.owner_id)

    def heartbeat(self, claim: Claim, *, start=False):
        with self.engine.begin() as db:
            params = claim.params()
            status = db.scalar(text("SELECT status FROM tasks WHERE id=:id FOR UPDATE"), params)
            if start and status == "cancelling":
                # The worker has not entered the graph. Acknowledge cancellation immediately.
                if db.scalar(text("""
                    UPDATE attempts SET finished_at=clock_timestamp()
                    WHERE task_id=:id AND attempt_no=:n AND finished_at IS NULL
                      AND execution_started_at IS NULL AND lease_until>clock_timestamp()
                    RETURNING true
                """), params):
                    _transition(db, claim.task, "cancelled")
                return False
            if status != "running":
                return False
            return bool(db.scalar(text("""
                UPDATE attempts SET lease_until=clock_timestamp()+make_interval(secs => :ttl),
                    execution_started_at=CASE WHEN :start THEN clock_timestamp()
                                              ELSE execution_started_at END
                WHERE task_id=:id AND attempt_no=:n AND finished_at IS NULL
                  AND lease_until>clock_timestamp() AND (NOT :start OR execution_started_at IS NULL)
                RETURNING true
            """), dict(**params, ttl=LEASE_SECONDS, start=start)))

    def finish(self, claim: Claim, status: str, report=None) -> bool:
        if status not in TERMINAL:
            raise ValueError("Invalid terminal state")
        if (status in {"completed", "partial", "insufficient"}) != (report is not None):
            raise ValueError("Report and outcome disagree")
        with self.engine.begin() as db:
            params = claim.params()
            task = db.execute(text("""
                SELECT status,owner_id FROM tasks WHERE id=:id FOR UPDATE
            """), params).one()
            if task.status not in ("running", "cancelling"):
                return False
            if task.status == "cancelling":
                status, report = "cancelled", None
            valid = db.scalar(text("""
                UPDATE attempts SET finished_at=clock_timestamp()
                WHERE task_id=:id AND attempt_no=:n AND finished_at IS NULL
                  AND lease_until>clock_timestamp() AND (:empty OR execution_started_at IS NOT NULL)
                RETURNING true
            """), dict(**params, empty=report is None))
            if not valid:
                return False
            if report:
                wm, markdown = report
                ed = wm.extracted_data
                db.execute(text("""
                    INSERT INTO runs(id,owner_id,task_id,attempt_no,stock_code,company_name,
                                     fiscal_year,timestamp,status,report_md,json_data)
                    VALUES (:rid,:owner,:id,:n,:stock,:company,:year,now()::text,:status,:md,:data)
                """), dict(**params, rid=UUID(wm.metadata.run_id), owner=task.owner_id,
                           stock=ed.stock_code, company=ed.company_name, year=ed.fiscal_year,
                           status=status, md=markdown, data=Jsonb(wm.to_dict())))
            _transition(db, claim.task, status)
            return True
