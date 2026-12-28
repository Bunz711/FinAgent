"""Prove timing boundaries and reconcile the API, PostgreSQL and per-attempt JSON."""
import json
import multiprocessing as mp
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from src.storage.dispatch import TaskQueue
from src.storage.model_limits import QuotaExceeded
from src.storage.task_trace import task_trace
from src.utils.tracer import PipelineTracer
from src.worker import consume
from tests import test_postgres as fixtures
from tests.test_dispatch import REQUEST, expire, simulated
from tests.test_postgres import browser, sign_in

cluster, pg, members = fixtures.cluster, fixtures.pg, fixtures.members


def test_graph_trace_reconciliation(pg, members, monkeypatch, tmp_path):
    from evals.baseline import ScriptedModel, graph, snapshot

    pw, (alice, bob) = members
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_B_API_KEY", "offline")
    a, b = ScriptedModel("retry"), ScriptedModel("normal", True)
    monkeypatch.setattr(graph, "fetch_all", lambda *args, **kw: snapshot("normal"))
    monkeypatch.setattr(graph, "create_llm_a", lambda cfg: a)
    monkeypatch.setattr(graph, "create_llm_b", lambda cfg: b)
    q = TaskQueue(pg)
    task = q.submit(alice.id, "trace", REQUEST)
    url = f"/api/v1/tasks/{task}/trace"
    with browser() as client:
        assert client.get(url).status_code == 401
        sign_in(client, bob.username, pw)
        assert client.get(url).status_code == 404
        sign_in(client, alice.username, pw)
        assert client.get(url).json()["wall_ms"] is None
        assert consume(q, q.claim("internal-host"))
        response = client.get(url)
        assert "internal-host" not in response.text and "合成样本" not in response.text
        result = response.json()
    trace = json.loads(next((tmp_path/"analysis_logs").glob("trace*.json")).read_text())
    assert trace["task_id"] == result["task_id"] == str(task)
    assert trace["attempt_no"] == 1
    assert result["summary"]["unknown_usage"] == trace["missing_usage"] == 7
    assert result["summary"]["measured_calls"] == 7
    spans = {s["metadata"]["call_id"]: s for s in trace["spans"] if s["type"] == "llm"}
    assert len(spans) == 7
    for c in result["calls"]:
        span = spans[c["call_id"]]
        assert c["stage"] == span["metadata"]["stage"]
        assert abs(c["provider_ms"] - span["duration_ms"]) < 0.06
        assert c["admission_ms"] >= 0
    assert [c["stage"] for c in result["calls"]].count("growth") == 2
    assert result["calls"][-1]["stage"] == "synthesis"
    attempt = result["attempts"][0]
    total = sum(attempt[k] for k in ("queue_ms", "start_delay_ms", "execution_window_ms"))
    assert result["wall_ms"] == pytest.approx(total + result["publication_ms"], abs=0.005)


def test_trace_recovery_denial_and_usage(pg, members):
    _, (alice, _) = members
    q = TaskQueue(pg)
    task = q.submit(alice.id, "recover", REQUEST)
    q.claim("lost")
    expire(pg)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET calls_per_analysis=2"))

    def engine(config, **kwargs):
        config.tracer = PipelineTracer()
        with config.tracer.trace_step("growth"):
            with config.model_call("scripted") as ctx:
                ctx.record_usage(SimpleNamespace(usage_metadata={
                    "input_tokens": 14, "output_tokens": 3, "total_tokens": 17}))
            with pytest.raises(RuntimeError), config.model_call("scripted"):
                raise RuntimeError("private error")
            with pytest.raises(QuotaExceeded), config.model_call("scripted"):
                pytest.fail("must not be admitted")
        return simulated()

    assert consume(q, q.claim("replacement"), engine=engine)
    trace = task_trace(pg, alice.id, task)
    assert len(trace["attempts"]) == 2
    assert trace["attempts"][0]["execution_window_ms"] is None
    assert trace["attempts"][1]["queue_ms"] >= 0
    assert trace["denials"][0]["reason"] == "budget"
    assert "private error" not in str(trace)
    assert trace["summary"] == dict(admitted=2, denied=1, outcomes={"ok": 1, "error": 1},
                                    known_tokens=17, unknown_usage=1, measured_calls=2)


def test_local_wait_is_not_provider_time(pg, members, monkeypatch):
    _, (alice, _) = members
    q = TaskQueue(pg)
    task = q.submit(alice.id, "slow", REQUEST)

    def engine(config, **kwargs):
        config.tracer = PipelineTracer()
        budget = config.model_budget
        reserve = budget.reserve

        def slow(model):
            time.sleep(0.08)
            return reserve(model)

        monkeypatch.setattr(budget, "reserve", slow)
        with config.model_call("fixture"):
            pass
        return simulated()

    assert consume(q, q.claim("one"), engine=engine)
    call = task_trace(pg, alice.id, task)["calls"][0]
    assert call["admission_ms"] >= 75
    assert call["provider_ms"] < call["admission_ms"]


def _blocked_worker(url, ready):
    q = TaskQueue(create_engine(url))

    def blocked(config, **kwargs):
        config.tracer = PipelineTracer()
        with config.model_call("scripted"):
            ready.set()
            time.sleep(45)

    consume(q, q.claim("lost"), engine=blocked)


def test_crash_after_admission(pg, members):
    from src.storage.model_limits import ModelBudget

    _, (alice, _) = members
    q = TaskQueue(pg)
    task = q.submit(alice.id, "lost", REQUEST)
    ctx = mp.get_context("spawn")
    ready = ctx.Event()
    worker = ctx.Process(target=_blocked_worker, args=(pg.url, ready))
    worker.start()
    try:
        assert ready.wait(20)
    finally:
        if worker.is_alive():
            worker.kill()
        worker.join(5)
    expire(pg)
    assert q.claim("survivor") is None
    with pg.begin() as db:
        db.execute(text("UPDATE model_calls SET lease_until=now()-interval '1 second'"))
    budget = ModelBudget(pg, alice.id)
    budget.finish(budget.reserve("other"), "ok")
    trace = task_trace(pg, alice.id, task)
    assert trace["status"] == "timed_out" and trace["run_id"] is None
    assert trace["summary"]["outcomes"] == {"expired": 1}
    assert trace["summary"]["unknown_usage"] == 1
    assert trace["calls"][0]["provider_ms"] is None
    assert len(trace["attempts"]) == 1 and trace["publication_ms"] is None
