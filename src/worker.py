"""One sequential PostgreSQL consumer per process. Run with python -m src.worker."""
import logging
import os
import socket
import time
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from src.application.analysis import run_analysis
from src.application.history import outcome
from src.output.report_generator import render_markdown_report
from src.settings import WebSettings, accounts_enabled, load_environment
from src.storage.dispatch import LEASE_SECONDS, Claim, TaskQueue
from src.storage.postgres import get_engine
from src.storage.model_limits import ModelBudget

log = logging.getLogger(__name__)


def prepare(wm):
    status = outcome(wm, False)
    if status == "failed":
        return status, None
    if status == "complete":
        fc = wm.fact_check
        verified = wm.metadata.research.get("complete") or (fc and fc.total_claims > 0 and fc.verified_count == fc.total_claims
                    and not fc.mismatch_count and not fc.unverifiable_count)
        status = "completed" if verified and not wm.checklist_warnings else "partial"
    if not wm.metadata.run_id:
        wm.metadata.run_id = str(uuid4())
    return status, (wm, render_markdown_report(wm))


def consume(queue: TaskQueue, claim: Claim, *, engine=None, timeout=600):
    if not queue.heartbeat(claim, start=True):
        # Cancellation may have won between claim and start. Never run twice.
        return False
    done, cancel = Event(), Event()
    deadline = time.monotonic() + timeout

    def monitor():
        while not done.wait(min(LEASE_SECONDS / 3, max(0, deadline - time.monotonic()))):
            try:
                if time.monotonic() < deadline and queue.heartbeat(claim):
                    continue
            except SQLAlchemyError:
                log.warning("Heartbeat unavailable for %s", claim.task)
            cancel.set()
            return

    thread = Thread(target=monitor, daemon=True)
    thread.start()
    try:
        try:
            budget = ModelBudget(queue.engine, claim.owner, claim)
            wm = run_analysis(claim.request, cancel=cancel, engine=engine, budget=budget,
                              on_event=lambda event: queue.progress(claim, event))
            status, report = prepare(wm)
        except Exception as exc:
            log.error("Task %s failed (%s)", claim.task, type(exc).__name__)
            status, report = "failed", None
        if time.monotonic() >= deadline:
            status, report = "timed_out", None
        elif cancel.is_set():
            status, report = "failed", None
        return queue.finish(claim, status, report)
    finally:
        done.set()
        thread.join()


def main():
    load_environment()
    if not accounts_enabled():
        raise SystemExit("Set FINAGENT_AUTH_MODE=accounts and configure PostgreSQL")
    if not (os.getenv("LLM_A_API_KEY") or os.getenv("LLM_B_API_KEY")):
        raise SystemExit("No model credentials configured")
    queue = TaskQueue(get_engine())
    name = f"{socket.gethostname()}:{os.getpid()}"
    timeout = WebSettings.from_env().stream_timeout
    while True:
        try:
            claim = queue.claim(name)
            if claim:
                consume(queue, claim, timeout=timeout)
            else:
                time.sleep(0.5)
        except SQLAlchemyError as exc:
            log.error("Database operation failed (%s)", type(exc).__name__)
            time.sleep(2)


if __name__ == "__main__":
    main()
