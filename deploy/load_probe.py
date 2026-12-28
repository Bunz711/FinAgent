"""Isolated Compose experiment. Only called after the smoke test on scripted models."""
import http.cookiejar
import json
import math
import secrets
import time
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier


def percentile(values, fraction):
    return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 2)


def measure(request, compose, first, output, policy=None):
    password = secrets.token_urlsafe(30)
    compose("exec", "-T", "web", "python", "-c", """
import sys
from src.storage.accounts import create_user
create_user('second', sys.stdin.read())
""", stdin=password)
    # Preserve the Phase 2.1 --load-report protocol even after changing the defaults.
    mode = policy or "fifo"
    if mode not in ("fifo", "reserve", "fair_reserve"):
        raise ValueError(mode)
    compose("exec", "-T", "web", "python", "-c", """
import sys
from sqlalchemy import text
from src.storage.postgres import get_engine
mode = sys.stdin.read()
with get_engine().begin() as db:
    db.execute(text("UPDATE model_policy SET reserve_calls=:n, fair_dispatch=:fair"),
               {"n": 0 if mode == "fifo" else 6, "fair": mode == "fair_reserve"})
    assert db.scalar(text("SELECT count(*) FROM model_calls WHERE started_at > clock_timestamp()-interval '60 seconds'")) == 6
""", stdin=mode)
    second = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    request("/api/auth/login", {"username": "second", "password": password}, client=second)
    clients = (first, second)
    payload = {"stock_code": "600000", "year": "2022"}
    results = []

    def burst(size, trial):
        barrier = Barrier(size)

        def submit(i):
            user = (i + trial) % 2
            barrier.wait(timeout=10)
            start = time.monotonic()
            data = request("/api/v1/tasks", payload, f"burst-{size}-{trial}-{i}", client=clients[user])
            return user, data["task_id"], (time.monotonic() - start) * 1000

        with ThreadPoolExecutor(size) as pool:
            pending = list(pool.map(submit, range(size)))
        assert len({task for _, task, _ in pending}) == size
        deadline = time.monotonic() + 90
        rows = []
        while pending:
            if time.monotonic() >= deadline:
                raise TimeoutError("unfinished burst")
            for item in list(pending):
                user, task, submit_ms = item
                path = f"/api/v1/tasks/{task}"
                state = request(path, client=clients[user])
                if state["status"] in ("queued", "running", "cancelling"):
                    continue
                trace = request(path + "/trace", client=clients[user])
                attempt = trace["attempts"][0]
                rows.append(dict(user=user, reserved=attempt["reserved_calls"],
                                 unused=attempt["unused_at_close"], status=trace["status"], submit_ms=round(submit_ms, 3),
                                 queue_ms=trace["attempts"][0]["queue_ms"], wall_ms=trace["wall_ms"],
                                 publication_ms=trace["publication_ms"], summary=trace["summary"],
                                 denial_reasons=dict(Counter(d["reason"] for d in trace["denials"])),
                                 admission_ms=[round(c["admission_ms"], 3) for c in trace["calls"]],
                                 provider_ms=[round(c["provider_ms"], 3) for c in trace["calls"]]))
                pending.remove(item)
            if pending:
                time.sleep(0.1)
        return rows

    # The smoke request consumed six calls in the current 60s window.
    control = burst(12, -1)
    admitted = sum(r["summary"]["admitted"] for r in control)
    denied = sum(r["denial_reasons"].get("rpm", 0) for r in control)
    print("Default RPM control", Counter(r["status"] for r in control),
          "admitted", admitted, "rpm_denied", denied, flush=True)
    if policy:
        result = comparison(mode, control)
        output.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result["summary"]), flush=True)
        return
    assert admitted <= 60 and denied > 0
    # Only the isolated smoke database is modified. Keep all concurrency limits intact.
    compose("exec", "-T", "web", "python", "-c", """
from sqlalchemy import text
from src.storage.postgres import get_engine
with get_engine().begin() as db:
    db.execute(text("UPDATE model_policy SET rpm=10000"))
""")
    for size in (1, 3, 6, 12):
        rows = []
        for trial in range(3):
            for row in burst(size, trial):
                rows.append(dict(trial=trial + 1, **row))
        summary = dict(size=size, submitted=len(rows),
                       completed=sum(r["status"] == "completed" for r in rows),
                       within_2s=sum(r["status"] == "completed" and r["wall_ms"] <= 2000 for r in rows))
        for key in ("submit_ms", "queue_ms", "wall_ms", "publication_ms", "admission_ms", "provider_ms"):
            values = [v for row in rows for v in (row[key] if isinstance(row[key], list) else [row[key]])]
            summary[key] = {f"p{q}": percentile(values, q/100) for q in (50, 95)}
        print(json.dumps(summary), flush=True)
        results.append(dict(summary=summary, tasks=rows))
    output.write_text(json.dumps(dict(workers=3, users=2, trials=3, model_delay_ms=50, rpm=10000,
                                      model_concurrency=6, owner_concurrency=4, paid_calls=0,
                                      default_rpm_control=dict(rpm=60, prior_calls=6,
                                                               admitted=admitted, rpm_denied=denied,
                                                               tasks=control), results=results), indent=2) + "\n")
    for result in results:
        for row in result["tasks"]:
            assert row["status"] == "completed"
            assert row["summary"]["admitted"] == row["summary"]["unknown_usage"] == 6


def comparison(mode, rows):
    """Report fixed-deadline delivery separately from eventual completion."""
    def metrics(group):
        return {
            "tasks": len(group),
            "completed_10s": sum(r["status"] == "completed" and r["wall_ms"] <= 10000 for r in group),
            "completed": sum(r["status"] == "completed" for r in group),
            "partial": sum(r["status"] == "partial" for r in group),
            "failed": sum(r["status"] == "failed" for r in group),
            "calls": sum(r["summary"]["admitted"] for r in group),
            "calls_on_incomplete": sum(r["summary"]["admitted"] for r in group if r["status"] != "completed"),
            "denied": sum(r["summary"]["denied"] for r in group),
            "queue_p50_ms": percentile([r["queue_ms"] for r in group], 0.5),
            "queue_max_ms": max(r["queue_ms"] for r in group),
            "wall_p95_ms": percentile([r["wall_ms"] for r in group], 0.95),
        }
    return dict(mode=mode, rpm=60, warmup_calls=6, model_delay_ms=50, paid_calls=0, workers=3,
                summary=metrics(rows), users=[metrics([r for r in rows if r["user"] == u])
                                             for u in (0, 1)], tasks=rows)
