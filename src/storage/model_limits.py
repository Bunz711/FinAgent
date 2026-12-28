"""Shared request admission for the A/B models. No DB connection during inference."""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil
from threading import Event, Thread
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

LEASE = 180


class QuotaExceeded(RuntimeError):
    """A local rejection, never a provider request."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def _retry_after(value):
    try:
        return max(1, int(value))
    except (ValueError, TypeError):
        try:
            remaining = parsedate_to_datetime(value) - datetime.now(timezone.utc)
            return max(1, ceil(remaining.total_seconds()))
        except (ValueError, TypeError, OverflowError):
            return 60


def rpm_capacity(db, policy, now, claim=None):
    """Caller holds the policy lock. Count spent requests once, plus unused live holds."""
    spent = db.scalar(text("""
        SELECT count(*) FROM model_calls WHERE started_at>:now - interval '60 seconds'
    """), {"now": now})
    held = db.execute(text("""
        SELECT a.task_id, a.attempt_no,
               greatest(a.reserved_calls - (
                   SELECT count(*) FROM model_calls c
                   WHERE c.task_id=a.task_id AND c.attempt_no=a.attempt_no
               ), 0) AS remaining
        FROM attempts a JOIN tasks t ON t.id=a.task_id
        WHERE a.finished_at IS NULL AND t.status='running' AND a.reserved_calls>0
    """)).all()
    # Tasks may spend their own hold. Retries and legacy traffic cannot use another's.
    protected = sum(row.remaining for row in held
                    if not claim or (row.task_id, row.attempt_no) != (claim.task, claim.attempt))
    return policy.rpm - spent - protected


class ModelBudget:
    def __init__(self, engine: Engine, owner: UUID, claim=None):
        self.engine = engine
        self.owner = owner
        self.claim = claim
        self.analysis_id = claim.task if claim else uuid4()

    def reserve(self, model: str):
        """Return None for temporary contention. Budget and rate denial fail fast."""
        with self.engine.begin() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            policy = db.execute(text("SELECT * FROM model_policy FOR UPDATE")).one()
            now = db.scalar(text("SELECT clock_timestamp()"))
            if policy.blocked_until and policy.blocked_until > now:
                raise QuotaExceeded("cooldown", "模型服务限流冷却中")
            if self.claim and not db.scalar(text("""
                SELECT true FROM tasks t JOIN attempts a ON a.task_id=t.id
                WHERE t.id=:id AND t.owner_id=:owner AND t.status='running'
                  AND a.attempt_no=:n AND a.finished_at IS NULL AND a.execution_started_at IS NOT NULL
                  AND a.lease_until>clock_timestamp() FOR SHARE OF t
            """), dict(**self.claim.params(), owner=self.owner)):
                raise QuotaExceeded("inactive", "任务已取消或租约已过期")
            db.execute(text("""
                UPDATE model_calls SET outcome='expired',finished_at=lease_until
                WHERE outcome='active' AND lease_until<=:now
            """), {"now": now})
            used = db.scalar(text("SELECT count(*) FROM model_calls WHERE analysis_id=:id"),
                             {"id": self.analysis_id})
            if used >= policy.calls_per_analysis:
                raise QuotaExceeded("budget", "本次分析的模型调用额度已用尽")
            if rpm_capacity(db, policy, now, self.claim) <= 0:
                raise QuotaExceeded("rpm", "模型每分钟请求额度已用尽")
            active, mine = db.execute(text("""
                SELECT count(*), count(*) FILTER (WHERE owner_id=:owner)
                FROM model_calls WHERE outcome='active'
            """), {"owner": self.owner}).one()
            if active >= policy.concurrency or mine >= policy.owner_concurrency:
                return None
            call = uuid4()
            db.execute(text("""
                INSERT INTO model_calls(id,owner_id,analysis_id,model,task_id,attempt_no,
                                        outcome,lease_until)
                VALUES (:id,:owner,:analysis,:model,:task,:attempt,'active',
                        clock_timestamp()+make_interval(secs => :ttl))
            """), dict(id=call, owner=self.owner, analysis=self.analysis_id, model=model,
                       task=self.claim.task if self.claim else None,
                       attempt=self.claim.attempt if self.claim else None, ttl=LEASE))
            return call

    def finish(self, call, outcome, span=None, cooldown=0):
        known = span and span.metadata.get("usage_source") == "provider"
        with self.engine.begin() as db:
            if cooldown:
                db.execute(text("""
                    UPDATE model_policy SET blocked_until=greatest(blocked_until,
                        clock_timestamp()+make_interval(secs => :seconds))
                """), {"seconds": cooldown})
            db.execute(text("""
                UPDATE model_calls SET outcome=:outcome,finished_at=clock_timestamp(),
                    input_tokens=:i,output_tokens=:o,stage=:stage,
                    admission_ms=:admission,provider_ms=:provider WHERE id=:id AND outcome='active'
            """), dict(id=call, outcome=outcome, i=span.input_tokens if known else None,
                       o=span.output_tokens if known else None,
                       stage=span.metadata.get("stage") if span else None,
                       admission=span.metadata.get("admission_ms") if span else None,
                       provider=span.duration_ms if span else None))

    def _renew(self, call, done):
        while not done.wait(LEASE / 3):
            try:
                with self.engine.begin() as db:
                    if not db.scalar(text("""
                        UPDATE model_calls SET lease_until=clock_timestamp()+make_interval(secs => :ttl)
                        WHERE id=:id AND outcome='active' AND lease_until>clock_timestamp()
                        RETURNING true
                    """), dict(id=call, ttl=LEASE)):
                        return
            except SQLAlchemyError:
                return  # No new requests on a database outage. Expiry releases the slot.

    def _acquire(self, config, model, deadline):
        first = True
        while True:
            if config.is_cancelled():
                raise QuotaExceeded("cancelled", "分析已取消")
            if not first and time.monotonic() >= deadline:
                raise QuotaExceeded("wait_timeout", "等待模型并发额度超时")
            first = False
            call = self.reserve(model)
            if call:
                return call
            delay = min(0.2, max(0, deadline - time.monotonic()))
            if config.cancel_event is not None:
                config.cancel_event.wait(delay)
            else:
                time.sleep(delay)

    @contextmanager
    def invocation(self, config, model, wait=30):
        start = time.monotonic()
        stage = config.tracer.current_stage
        try:
            call = self._acquire(config, model, start + wait)
        except QuotaExceeded as exc:
            if self.claim:
                elapsed = (time.monotonic() - start) * 1000
                try:
                    with self.engine.begin() as db:
                        db.execute(text("""
                            INSERT INTO model_denials(task_id,attempt_no,stage,reason,admission_ms)
                            VALUES (:id,:n,:stage,:reason,:ms)
                        """), dict(**self.claim.params(), stage=stage, reason=exc.reason, ms=elapsed))
                except SQLAlchemyError:
                    logging.getLogger(__name__).warning("Missing admission trace for %s", self.claim.task)
            raise
        admission_ms = (time.monotonic() - start) * 1000
        done = Event()
        thread = Thread(target=self._renew, args=(call, done), daemon=True)
        outcome, cooldown, span = "error", 0, None
        try:
            thread.start()
            with config.tracer.trace_llm(model) as ctx:
                span = ctx.span
                span.metadata.update(call_id=str(call), stage=stage, admission_ms=admission_ms)
                yield ctx
            outcome = "ok"
        except Exception as exc:
            if getattr(exc, "status_code", None) == 429:
                outcome = "limited"
                headers = getattr(getattr(exc, "response", None), "headers", {})
                cooldown = _retry_after(headers.get("retry-after", 60))
            raise
        finally:
            done.set()
            self.finish(call, outcome, span, cooldown)
