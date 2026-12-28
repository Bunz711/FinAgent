"""Exercise real PostgreSQL transactions with synthetic analysis and independent processes."""
import json
import multiprocessing as mp
import os
import time
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from uuid import UUID

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from src.application.analysis import AnalysisRequest
from src.models.working_memory import DimensionAnalysis, FactCheckReport, WorkingMemory
from src.storage.dispatch import TaskQueue
from src.storage.postgres import LOCAL_USER, PostgresHistory
from src.worker import consume, prepare
from tests.test_postgres import browser, cluster, members, pg, sign_in  # noqa: F401

REQUEST = AnalysisRequest("600519", year="2022")


def simulated(**kwargs):
    time.sleep(0.05)
    wm = WorkingMemory()
    wm.extracted_data.stock_code = "600519"
    wm.dimension_results = {
        name: DimensionAnalysis(dimension=name, summary="模拟结果") for name in
        ("growth", "profitability", "financial_health", "operational_efficiency", "valuation")
    }
    wm.dimension_results["_synthesis"] = {"one_line_summary": "模拟结果"}
    wm.fact_check = FactCheckReport(total_claims=5, verified_count=5, accuracy_pct=1.0)
    return wm


def expire(pg):
    with pg.begin() as db:
        db.execute(text("UPDATE attempts SET lease_until=now()-interval '1 second' WHERE finished_at IS NULL"))


def test_commands(pg, members):
    pw, (alice, bob) = members
    url = "/api/v1/tasks"
    headers = {"Idempotency-Key": "abc"}
    data = {"stock_code": "600519", "year": "2022"}
    with browser() as a, browser() as b:
        assert a.post(url, headers=headers, json=data).status_code == 401
        sign_in(a, alice.username, pw)
        sign_in(b, bob.username, pw)
        assert a.post(url, json=data).status_code == 422
        assert a.post(url, headers=headers, json=dict(data, owner_id=str(bob.id))).status_code == 422
        first = a.post(url, headers=headers, json=data)
        assert first.status_code == 202
        task = first.json()["task_id"]
        assert a.post(url, headers=headers, json=data).json() == first.json()
        assert a.post(url, headers=headers, json=dict(data, year="2023")).status_code == 409
        other = b.post(url, headers=headers, json=data).json()["task_id"]
        assert other != task
        path = f"{url}/{task}"
        assert b.get(path).status_code == b.post(path+"/cancel").status_code == 404
        assert b.post(f"{url}/{other}/cancel").json()["status"] == "cancelled"
        assert a.get(path).json()["status"] == "queued"
        q = TaskQueue(pg)
        assert consume(q, q.claim("one"), engine=simulated)
        result = a.get(path).json()
        assert result["status"] == "completed"
        assert a.get("/api/history/"+result["run_id"]).status_code == 200
        assert b.get("/api/history/"+result["run_id"]).status_code == 404
        assert a.post(path+"/cancel").json()["status"] == "completed"
        assert a.post(url, headers=headers, json=data).json() == first.json()
        assert q.claim("two") is None


def test_submit_race(pg):
    q = TaskQueue(pg)
    with ThreadPoolExecutor(12) as pool:
        ids = list(pool.map(lambda _: q.submit(LOCAL_USER, "one", REQUEST), range(20)))
    assert len(set(ids)) == 1
    with pg.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM events")) == 1


def _abandon(url, pipe):
    engine = create_engine(url)
    pipe.send(TaskQueue(engine).claim("lost"))
    time.sleep(30)


def test_crash_and_late_publication(pg):
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "one", REQUEST)
    ctx = mp.get_context("spawn")
    reader, writer = ctx.Pipe(False)
    child = ctx.Process(target=_abandon, args=(pg.url, writer))
    child.start()
    try:
        assert reader.poll(15)
        old = reader.recv()
    finally:
        child.kill()
        child.join(5)
    assert old.task == task and q.heartbeat(old)
    expire(pg)
    assert not q.heartbeat(old)
    new = q.claim("replacement")
    assert new.task == task and new.attempt == 2
    assert not q.finish(old, *prepare(simulated()))
    assert consume(q, new, engine=simulated)
    assert not q.finish(new, *prepare(simulated()))
    with pg.connect() as db:
        assert db.execute(text("SELECT attempt_no FROM runs")).scalars().all() == [2]
        assert db.execute(text("SELECT kind FROM events ORDER BY seq")).scalars().all() == [
            "queued", "running", "queued", "running", "completed"]


@pytest.mark.parametrize("cancel", [False, True])
def test_no_replay_after_execution(pg, cancel):
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "one", REQUEST)
    c = q.claim("one")
    assert q.heartbeat(c, start=True)
    assert not q.heartbeat(c, start=True)
    if cancel:
        assert q.cancel(LOCAL_USER, task) == "cancelling"
    expire(pg)
    assert not q.finish(c, *prepare(simulated()))
    assert q.claim("two") is None
    assert q.read(LOCAL_USER, task)["status"] == ("cancelled" if cancel else "timed_out")


def test_cancel_wins(pg):
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "one", REQUEST)
    c = q.claim("one")
    assert q.heartbeat(c, start=True)
    assert q.cancel(LOCAL_USER, task) == "cancelling"
    assert q.finish(c, *prepare(simulated()))
    assert q.read(LOCAL_USER, task)["status"] == "cancelled"
    assert not PostgresHistory(pg, LOCAL_USER).list_runs()


def test_atomic_publication(pg):
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "one", REQUEST)
    c = q.claim("one")
    assert q.heartbeat(c, start=True)
    wm = simulated()
    wm.fact_check = None
    status, report = prepare(wm)
    assert status == "partial"
    PostgresHistory(pg, LOCAL_USER).save_run(wm, "existing", "partial")
    with pytest.raises(IntegrityError):
        q.finish(c, status, report)
    assert q.read(LOCAL_USER, task)["status"] == "running"
    assert q.heartbeat(c)
    assert q.finish(c, "failed")


def _race(url, barrier, results):
    engine = create_engine(url)
    q = TaskQueue(engine)
    name = str(os.getpid())
    samples = []
    barrier.wait(20)
    for i in range(500):
        before = time.perf_counter()
        claim = q.claim(name)
        samples.append((bool(claim), (time.perf_counter()-before)*1000))
        if i == 0:
            barrier.wait(20)  # all six tried before anyone can finish
        if claim:
            assert consume(q, claim, engine=simulated)
        else:
            with engine.connect() as db:
                if not db.scalar(text("SELECT count(*) FROM tasks WHERE status='queued'")):
                    break
            time.sleep(0.01)
    results.put(samples)
    engine.dispose()


@pytest.mark.parametrize("trial", [1, 2, 3])
def test_twenty_tasks_six_processes(pg, trial):
    q = TaskQueue(pg)
    with ThreadPoolExecutor(10) as pool:
        tasks = set(pool.map(lambda i: q.submit(LOCAL_USER, str(i), REQUEST), range(20)))
    assert len(tasks) == 20
    ctx = mp.get_context("spawn")
    barrier, results = ctx.Barrier(6), ctx.Queue()
    children = [ctx.Process(target=_race, args=(pg.url, barrier, results)) for _ in range(6)]
    for child in children:
        child.start()
    try:
        samples = [results.get(timeout=35) for _ in children]
        for child in children:
            child.join(5)
            assert child.exitcode == 0
    finally:
        for child in children:
            if child.is_alive():
                child.kill()
                child.join()
    assert sum(s[0][0] for s in samples) == 3
    with pg.connect() as db:
        assert set(db.scalars(text("SELECT task_id FROM runs WHERE status='completed'"))) == tasks
        assert db.scalar(text("SELECT count(*) FROM attempts")) == 20
        peak = db.scalar(text("""
            SELECT max(active) FROM (
                SELECT sum(delta) OVER(ORDER BY ts,delta) active FROM (
                    SELECT started_at ts, 1 delta FROM attempts UNION ALL
                    SELECT finished_at, -1 FROM attempts
                ) changes
            ) counts
        """))
        assert peak == 3
        waits = list(db.scalars(text("""
            SELECT extract(epoch FROM a.started_at-t.created_at)::float*1000
            FROM attempts a JOIN tasks t ON t.id=a.task_id
        """)))
        elapsed = db.scalar(text("""
            SELECT extract(epoch FROM max(a.finished_at)-min(t.created_at))::float*1000
            FROM attempts a JOIN tasks t ON t.id=a.task_id
        """))
    claims = [ms for sample in samples for ok, ms in sample if ok]
    empty = [ms for sample in samples for ok, ms in sample if not ok]
    print("QUEUE_METRICS", json.dumps(dict(
        trial=trial, submitted=len(tasks), completed=len(claims), peak=int(peak), processes=len(children),
        batch_ms=round(elapsed, 2), claim_median_ms=round(median(claims), 2), empty_polls=len(empty),
        empty_median_ms=round(median(empty), 2), wait_median_ms=round(median(waits), 2),
        wait_max_ms=round(max(waits), 2))))


def test_cancel_before_start(pg):
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "one", REQUEST)
    c = q.claim("one")
    assert q.cancel(LOCAL_USER, task) == "cancelling"
    assert not consume(q, c, engine=lambda **kw: pytest.fail("unexpected execution"))
    assert q.read(LOCAL_USER, task)["status"] == "cancelled"


def test_second_abandoned_claim_is_terminal(pg):
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "one", REQUEST)
    for n in [1, 2]:
        assert q.claim("one").attempt == n
        expire(pg)
    assert q.claim("one") is None
    assert q.read(LOCAL_USER, task)["status"] == "timed_out"


def test_live_renewal_and_timeout(pg, monkeypatch):
    from src import worker
    from src.storage import dispatch
    monkeypatch.setattr(dispatch, "LEASE_SECONDS", 1)
    monkeypatch.setattr(worker, "LEASE_SECONDS", 1)
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "one", REQUEST)

    def slow(**kwargs):
        time.sleep(1.2)
        assert q.claim("rival") is None
        return simulated()

    assert consume(q, q.claim("one"), engine=slow)
    assert q.read(LOCAL_USER, task)["status"] == "completed"
    task = q.submit(LOCAL_USER, "two", REQUEST)

    def stuck(config, **kwargs):
        if not config.cancel_event.wait(2):
            pytest.fail("missing timeout signal")
        return simulated()

    assert consume(q, q.claim("one"), engine=stuck, timeout=0.05)
    assert q.read(LOCAL_USER, task)["status"] == "timed_out"
    assert len(PostgresHistory(pg, LOCAL_USER).list_runs()) == 1
