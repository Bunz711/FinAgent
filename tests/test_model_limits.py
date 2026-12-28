"""Real PostgreSQL, scripted models and local transports. No provider network."""
import multiprocessing as mp
import time
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from src.application.analysis import AnalysisRequest, execute_analysis
from src.models.analysis_context import AnalysisConfig
from src.storage.dispatch import TaskQueue
from src.storage.model_limits import ModelBudget, QuotaExceeded
from src.storage.postgres import LOCAL_USER, PostgresHistory
from src.utils.tracer import PipelineTracer
from tests.test_postgres import cluster, pg  # noqa: F401


def _compete(url, owner, barrier, results):
    engine = create_engine(url)
    budget = ModelBudget(engine, owner)
    barrier.wait(20)
    call = budget.reserve("shared")
    barrier.wait(20)
    if call:
        budget.finish(call, "ok")
    results.put(bool(call))
    engine.dispose()


def _fetch(directory, barrier, results):
    from src.data_fetcher import akshare_fetcher as fetcher
    fetcher._AK_CACHE_DIR = directory
    fetcher._AK_CACHE_TTL = 60

    def fetch():
        with (directory / "requests").open("a") as f:
            f.write("hit\n")
        time.sleep(0.1)
        return {"price": 12}

    barrier.wait(20)
    results.put(fetcher._cached_fetch("public", fetch))


def race(target, args):
    ctx = mp.get_context("spawn")
    barrier, results = ctx.Barrier(len(args)), ctx.Queue()
    children = [ctx.Process(target=target, args=(*arg, barrier, results)) for arg in args]
    try:
        for child in children:
            child.start()
        values = [results.get(timeout=30) for _ in children]
        for child in children:
            child.join(5)
            assert child.exitcode == 0
        return values
    finally:
        for child in children:
            if child.is_alive():
                child.kill()
                child.join()


def test_global_and_owner_limits(pg):
    other = uuid4()
    with pg.begin() as db:
        db.execute(text("INSERT INTO users VALUES (:id,'test','bob')"), {"id": other})
        db.execute(text("UPDATE model_policy SET concurrency=3, owner_concurrency=2"))
    admitted = race(_compete, [(pg.url, user) for user in [LOCAL_USER, other]*3])
    assert sum(admitted) == 3
    with pg.connect() as db:
        assert sorted(db.scalars(text("SELECT count(*) FROM model_calls GROUP BY owner_id"))) == [1, 2]
    print("MODEL_RACE 6 contenders, 3 admitted, 2 max per owner")


def test_public_single_flight(tmp_path):
    assert race(_fetch, [(tmp_path,)]*4) == [{"price": 12}]*4
    assert (tmp_path / "requests").read_text().splitlines() == ["hit"]


def test_rpm_expiry_and_cancellation(pg):
    budget = ModelBudget(pg, LOCAL_USER)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET concurrency=1, rpm=2"))
    first = budget.reserve("A")
    assert budget.reserve("B") is None
    with pg.begin() as db:
        db.execute(text("UPDATE model_calls SET lease_until=now()-interval '1 second'"))
    second = budget.reserve("B")
    budget.finish(first, "ok")
    budget.finish(second, "error")
    with pytest.raises(QuotaExceeded, match="每分钟"):
        ModelBudget(pg, LOCAL_USER).reserve("other")
    with pg.begin() as db:
        assert db.scalar(text("SELECT count(*) FROM model_calls WHERE outcome='expired'")) == 1
        db.execute(text("UPDATE model_calls SET started_at=now()-interval '61 seconds'"))
    last = budget.reserve("A")
    assert last
    budget.finish(last, "ok")
    # Start the cancellation check with a fresh RPM window.
    with pg.begin() as db:
        db.execute(text("UPDATE model_calls SET started_at=now()-interval '61 seconds'"))
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "key", AnalysisRequest("600519"))
    claim = q.claim("worker")
    assert q.heartbeat(claim, start=True)
    q.cancel(LOCAL_USER, task)
    with pytest.raises(QuotaExceeded, match="取消"):
        ModelBudget(pg, LOCAL_USER, claim).reserve("A")


@pytest.mark.parametrize("limit,expected", [(24, 7), (5, 5)])
def test_graph_retry_budget(pg, monkeypatch, tmp_path, limit, expected):
    from evals.baseline import ScriptedModel, snapshot, graph
    from src.worker import consume
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_A_API_KEY", "offline")
    monkeypatch.setenv("LLM_B_API_KEY", "offline")
    a, b = ScriptedModel("retry"), ScriptedModel("normal", True)
    monkeypatch.setattr(graph, "fetch_all", lambda *a, **kw: snapshot("normal"))
    monkeypatch.setattr(graph, "create_llm_a", lambda cfg: a)
    monkeypatch.setattr(graph, "create_llm_b", lambda cfg: b)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET calls_per_analysis=:limit"), {"limit": limit})
    q = TaskQueue(pg)
    task = q.submit(LOCAL_USER, "retry", AnalysisRequest("600000"))
    assert consume(q, q.claim("worker"))
    assert sum(a.calls.values()) + sum(b.calls.values()) == expected
    with pg.connect() as db:
        assert db.scalar(text("""
            SELECT count(*) FROM model_calls WHERE task_id=:task AND outcome='ok'
              AND input_tokens IS NULL AND output_tokens IS NULL
        """), {"task": task}) == expected
        row = db.execute(text("SELECT status,json_data FROM runs")).one()
        assert row.json_data["metadata"]["missing_usage"] == expected
        if limit == 5:
            assert row.status == "partial"
            assert not b.calls
    print(f"MODEL_RETRY limit={limit} invoked={expected} unknown={expected}")


def test_sdk_429_does_not_retry(pg, monkeypatch):
    import httpx
    from openai import RateLimitError
    from src.graph import agents

    calls = []

    def limited(request):
        calls.append(request.url.path)
        return httpx.Response(429, headers={"retry-after": "15"}, json={"error": "limited"})

    client = httpx.Client(transport=httpx.MockTransport(limited))
    monkeypatch.setattr(agents, "_create_http_client", lambda: client)
    cfg = AnalysisConfig(model_budget=ModelBudget(pg, LOCAL_USER), tracer=PipelineTracer())
    model = agents.create_llm_a(cfg, api_key="test", base_url="https://offline.invalid/v1", model="offline")
    with pytest.raises(RateLimitError), cfg.model_call("offline"):
        model.invoke("test")
    assert len(calls) == cfg.tracer.llm_calls() == cfg.tracer.missing_usage() == 1
    with pytest.raises(QuotaExceeded, match="冷却"):
        ModelBudget(pg, LOCAL_USER).reserve("B")
    with pg.connect() as db:
        assert db.scalar(text("SELECT outcome FROM model_calls")) == "limited"
    client.close()


def test_account_application_usage(pg, monkeypatch):
    from langchain_core.messages import AIMessage
    from src.models.working_memory import WorkingMemory
    monkeypatch.setenv("FINAGENT_AUTH_MODE", "accounts")
    monkeypatch.setenv("FINAGENT_DATABASE_URL", str(pg.url))

    def fake(config, **kwargs):
        config.tracer = PipelineTracer()
        with config.model_call("test") as ctx:
            ctx.record_usage(AIMessage(content="ok", usage_metadata={
                "input_tokens": 50, "output_tokens": 3, "total_tokens": 53}))
        return WorkingMemory()

    execute_analysis(AnalysisRequest("600000"), history=PostgresHistory(pg, LOCAL_USER), engine=fake)
    with pg.connect() as db:
        assert db.execute(text("SELECT input_tokens, output_tokens FROM model_calls")).one() == (50, 3)


def test_cache_scope_and_invalidation(monkeypatch, tmp_path):
    import pandas as pd
    from src.data_fetcher import akshare_fetcher as fetcher
    from src.tools import calculator

    calls = []

    def indicators(symbol, start_year):
        calls.append((symbol, start_year))
        return pd.DataFrame([{"日期": start_year + "-12-31", "净资产收益率(%)": 12}])

    monkeypatch.setattr(fetcher.ak, "stock_financial_analysis_indicator", indicators)
    monkeypatch.setattr(fetcher.ak, "stock_financial_abstract_ths", lambda **kw: pd.DataFrame())
    fetcher._fetch_core_fields("600519", "2022")
    fetcher._fetch_key_ratios("600519", "2022")
    fetcher._fetch_key_ratios("600519", "2023")
    assert calls == [("600519", "2022"), ("600519", "2023")]
    monkeypatch.setattr(fetcher, "_AK_CACHE_TTL", 0)
    assert fetcher._cached_fetch("raw", lambda: 1, ttl=600) == 1
    assert fetcher._cached_fetch("raw", lambda: 2, ttl=600) == 2
    path = tmp_path / "shared.json"
    monkeypatch.setattr(calculator, "_BENCHMARK_FILE", path)
    monkeypatch.setattr(calculator, "_BENCHMARK_CACHE", None)
    calculator.update_benchmark_config("bank", {"roe": 0.2})
    assert calculator.load_benchmark_cache_info()["bank"]["roe"] == 0.2
    path.write_text('{"bank":{"roe":0.15}}')
    assert calculator.load_benchmark_cache_info()["bank"]["roe"] == 0.15


def test_exhausted_pool_skips_graph(pg, monkeypatch, tmp_path):
    from evals.baseline import ScriptedModel, snapshot, graph
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FINAGENT_AUTH_MODE", "accounts")
    monkeypatch.setenv("FINAGENT_DATABASE_URL", str(pg.url))
    monkeypatch.setenv("LLM_A_API_KEY", "offline")
    monkeypatch.setenv("LLM_B_API_KEY", "offline")
    model = ScriptedModel("normal")
    monkeypatch.setattr(graph, "fetch_all", lambda *a, **kw: snapshot("normal"))
    monkeypatch.setattr(graph, "create_llm_a", lambda cfg: model)
    monkeypatch.setattr(graph, "create_llm_b", lambda cfg: model)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET blocked_until=now()+interval '30 seconds'"))
    wm = execute_analysis(AnalysisRequest("600000"), history=PostgresHistory(pg, LOCAL_USER))
    assert not model.calls and wm.errors and "配额" in wm.errors[0]
    with pg.connect() as db:
        assert db.scalar(text("SELECT status FROM runs")) == "failed"
        assert not db.scalar(text("SELECT count(*) FROM model_calls"))


def test_stream_usage_and_release(pg):
    from langchain_core.messages import AIMessageChunk, HumanMessage
    from src.graph.agents import _make_agent_subgraph

    budget = ModelBudget(pg, LOCAL_USER)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET concurrency=1"))

    class Stream:
        model_name = "stream"

        def stream(self, messages):
            yield AIMessageChunk(content="first")
            assert budget.reserve("competing") is None
            yield AIMessageChunk(content="last")
            yield AIMessageChunk(content="", usage_metadata={
                "input_tokens": 90, "output_tokens": 10, "total_tokens": 100,
                "input_token_details": {"cache_read": 60}})

    config = AnalysisConfig(model_budget=budget, tracer=PipelineTracer(), streaming_enabled=True)
    graph = _make_agent_subgraph(config, Stream(), with_tools=False)
    graph.invoke({"messages": [HumanMessage(content="test")]})
    assert config.tracer.total_tokens() == 100 and config.tracer.missing_usage() == 0
    with pg.connect() as db:
        assert db.execute(text("SELECT input_tokens,output_tokens FROM model_calls")).one() == (90, 10)
    assert budget.reserve("next")


def test_cancel_wait_and_timeout(pg, monkeypatch):
    from threading import Event
    budget = ModelBudget(pg, LOCAL_USER)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET concurrency=1"))
    first = budget.reserve("active")
    cfg = AnalysisConfig(model_budget=budget, cancel_event=Event(), tracer=PipelineTracer())
    with pytest.raises(QuotaExceeded, match="超时"), budget.invocation(cfg, "waiting", wait=0):
        pytest.fail("must not dispatch")

    def on_wait(delay):
        cfg.cancel_event.set()
        budget.finish(first, "ok")

    monkeypatch.setattr(cfg.cancel_event, "wait", on_wait)
    with pytest.raises(QuotaExceeded, match="取消"), cfg.model_call("waiting"):
        pytest.fail("must not dispatch after cancellation")
    assert cfg.tracer.llm_calls() == 0
    with pg.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM model_calls")) == 1
