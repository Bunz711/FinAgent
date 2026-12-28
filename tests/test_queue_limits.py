"""Real PostgreSQL queue pressure, expiration and variable-length request probes."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from src.storage.dispatch import KeyConflict, QueueFull, TaskQueue
from src.storage.model_limits import ModelBudget
from src.storage.task_trace import task_trace
from src.utils.tracer import PipelineTracer
from src.worker import consume
from tests import test_postgres as fixtures
from tests.test_dispatch import REQUEST, expire, simulated
from tests.test_dispatch_budget import spend
from tests.test_postgres import browser, sign_in

cluster, pg, members = fixtures.cluster, fixtures.pg, fixtures.members


def overdue(pg):
    with pg.begin() as db:
        db.execute(text("UPDATE tasks SET queue_deadline_at=now()-interval '1 second'"))


def test_pressure_and_idempotency(pg, members):
    pw, (a, b) = members
    q = TaskQueue(pg)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET pending_limit=4,owner_pending_limit=3"))

    def submit(i):
        try:
            return q.submit(a.id, str(i), REQUEST)
        except QueueFull:
            return None

    with ThreadPoolExecutor(8) as pool:
        ids = list(pool.map(submit, range(32)))
    assert len(set(ids) - {None}) == 3
    key = next(i for i, task in enumerate(ids) if task)
    assert submit(key) == ids[key]
    with pytest.raises(KeyConflict):
        q.submit(a.id, str(key), type(REQUEST)(stock_code="000001"))
    other = q.submit(b.id, "other", REQUEST)
    claim = q.claim("w")
    with browser() as client:
        sign_in(client, b.username, pw)
        res = client.post("/api/v1/tasks", json={"stock_code": "600519"}, headers={"Idempotency-Key": "new"})
        assert res.status_code == 429
    assert q.cancel(claim.owner, claim.task) == "cancelling"
    with pytest.raises(QueueFull):
        q.submit(b.id, "new", REQUEST)
    assert q.finish(claim, "failed")
    assert q.submit(b.id, "new", REQUEST) != other


def test_expire_once_even_when_all_slots_busy(pg, members):
    _, (a, b) = members
    q = TaskQueue(pg)
    for i in range(3):
        q.submit(a.id, str(i), REQUEST)
    claims = [q.claim(str(i)) for i in range(3)]
    task = q.submit(b.id, "wait", REQUEST)
    assert q.read(b.id, task)["wait_reason"] == "concurrency"
    assert q.read(a.id, task) is None
    overdue(pg)
    assert q.read(b.id, task)["wait_reason"] == "deadline"
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: q.expire_queue(), range(4)))
    assert sum(results) == 1
    assert q.cancel(b.id, task) == "timed_out"
    assert [r.kind for r in q.events_after(b.id, task, 0)] == ["queued", "timed_out"]
    trace = task_trace(pg, b.id, task)
    assert trace["timeout_reason"] == "queue_timeout" and trace["wall_ms"] >= 0
    assert trace["attempts"] == trace["calls"] == []
    assert all(q.finish(c, "failed") for c in claims)


def test_recovery_keeps_deadline_and_cancel_wins_before_expiry(pg, members):
    _, (a, _) = members
    q = TaskQueue(pg)
    task = q.submit(a.id, "one", REQUEST)
    original = q.read(a.id, task)["queue_deadline_at"]
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET queue_timeout_s=600"))
    assert q.submit(a.id, "one", REQUEST) == task
    assert q.read(a.id, task)["queue_deadline_at"] == original
    c = q.claim("lost")
    other = q.submit(a.id, "cancel", REQUEST)
    assert q.cancel(a.id, other) == "cancelled"
    expire(pg)
    overdue(pg)
    assert q.claim("next") is None
    assert not q.heartbeat(c, start=True)
    assert q.read(a.id, other)["status"] == "cancelled"
    trace = task_trace(pg, a.id, task)
    assert trace["timeout_reason"] == "queue_timeout"
    assert len(trace["attempts"]) == 1 and trace["summary"]["admitted"] == 0


@pytest.mark.parametrize("rpm,length,expected", [(12, 2, 2), (12, 6, 6), (12, 9, 6), (15, 9, 9)])
def test_variable_requests_under_pressure(pg, members, rpm, length, expected):
    _, (a, b) = members
    q = TaskQueue(pg)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET rpm=:rpm"), {"rpm": rpm})
    one = q.submit(a.id, "variable", REQUEST)
    two = q.submit(b.id, "fixed", REQUEST)
    first, second = q.claim("one"), q.claim("two")
    third = q.submit(a.id, "wait", REQUEST)
    assert task_trace(pg, a.id, third)["wait_reason"] == "rpm"

    def engine(count):
        def compute(config, **kwargs):
            config.tracer = PipelineTracer()
            with config.tracer.trace_step("growth"):
                for _ in range(count):
                    with config.model_call("scripted"):
                        pass
            return simulated()
        return compute

    assert consume(q, first, engine=engine(length))
    assert consume(q, second, engine=engine(6))
    trace = task_trace(pg, a.id, one)
    peer = task_trace(pg, b.id, two)
    assert peer["status"] == "completed" and peer["summary"]["admitted"] == 6
    assert trace["attempts"][0]["unused_at_close"] == max(6 - expected, 0)
    assert trace["summary"]["admitted"] == expected
    assert trace["status"] == ("failed" if length > expected else "completed")
    assert [d["reason"] for d in trace["denials"]] == (["rpm"] if length > expected else [])
    assert q.claim("third") is None
    assert q.read(a.id, third)["wait_reason"] == "rpm"
    print("PROBE", json.dumps(dict(rpm=rpm, requested=length, admitted=trace["summary"]["admitted"],
                                   unused=trace["attempts"][0]["unused_at_close"], status=trace["status"],
                                   denied=trace["summary"]["denied"], peer=peer["summary"]["admitted"])))
    spend(ModelBudget(pg, a.id), rpm - expected - 6)


def test_persistent_cooldown(pg, members):
    _, (a, b) = members
    q = TaskQueue(pg)
    with pg.begin() as db:
        db.execute(text("""
            UPDATE model_policy SET pending_limit=4,owner_pending_limit=2,queue_timeout_s=1,
            blocked_until=now()+interval '1 minute'
        """))
    # Repeated bursts during an outage. Keep submitting while deadlines roll over.
    accepted, rejected, cancelled, peak = [], 0, 0, 0
    for tick in range(12):
        assert q.claim("polling") is None
        for owner in (a.id, b.id):
            for i in range(3):
                try:
                    task = q.submit(owner, f"{tick}-{i}", REQUEST)
                    accepted.append((owner, task))
                except QueueFull:
                    rejected += 1
        if tick == 0:
            assert q.cancel(*accepted[0]) == "cancelled"
            cancelled += 1
        with pg.connect() as db:
            peak = max(peak, db.scalar(text("SELECT count(*) FROM tasks WHERE status='queued'")))
        time.sleep(0.2)
    time.sleep(1)
    q.expire_queue()
    traces = [task_trace(pg, owner, task) for owner, task in accepted]
    expired = [t for t in traces if t["timeout_reason"] == "queue_timeout"]
    assert all(not t["calls"] and not t["attempts"] for t in traces)
    assert len(expired) == len(accepted) - cancelled and len(expired) >= 8
    assert peak == 4 and rejected > 0
    assert all(t["terminal_at"] >= t["queue_deadline_at"] for t in expired)
    print("PROBE", json.dumps(dict(submitted=len(accepted)+rejected, accepted=len(accepted),
                                   rejected=rejected, cancelled=cancelled, expired=len(expired),
                                   peak=peak, attempts=sum(len(t["attempts"]) for t in traces),
                                   calls=sum(len(t["calls"]) for t in traces))))


def test_replayed_timeout_reason_and_owner_scope(pg, members):
    pw, (a, b) = members
    q = TaskQueue(pg)
    task = q.submit(a.id, "queued", REQUEST)
    overdue(pg)
    assert q.claim("late") is None
    running = q.submit(a.id, "running", REQUEST)
    assert q.finish(q.claim("worker"), "timed_out")
    path = f"/api/v1/tasks/{task}"
    with browser() as client:
        sign_in(client, b.username, pw)
        for suffix in ("", "/trace", "/events"):
            assert client.get(path + suffix).status_code == 404
        sign_in(client, a.username, pw)
        state = client.get(path).json()
        assert state["status"] == "timed_out" and state["timeout_reason"] == "queue_timeout"
        assert state["last_seq"] == 2 and state["wait_reason"] is None
        replay = client.get(path + "/events?after=1").text
        assert replay.count("queue_timeout") == 1 and "id: 2" in replay
        assert client.get(path + "/trace").json()["timeout_reason"] == "queue_timeout"
        assert client.get(f"/api/v1/tasks/{running}").json()["timeout_reason"] is None
