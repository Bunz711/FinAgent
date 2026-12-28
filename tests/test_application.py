import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from src.application.analysis import AnalysisRequest, execute_analysis
from src.models.working_memory import WorkingMemory
from src.settings import WebSettings
from web import server


def test_execution_scope():
    engine = Mock(return_value=WorkingMemory())
    cancel = threading.Event()
    request = AnalysisRequest("600519", year="2024")
    execute_analysis(request, streaming=True, cancel=cancel, engine=engine)
    first = engine.call_args.kwargs
    assert first["config"].cancel_event is cancel
    assert first["config"].streaming_enabled
    assert first["stock_code"] == "600519" and first["year"] == "2024"
    execute_analysis(AnalysisRequest(pdf_path="report.pdf"), engine=engine)
    second = engine.call_args.kwargs
    assert second["pdf_path"] == "report.pdf" and second["stock_code"] is None
    assert second["config"].cancel_event is None
    assert second["config"] is not first["config"]


@pytest.mark.parametrize("stock", ["", "900123", "0１２３４５", "6x", "12345"])
def test_invalid_input(stock):
    with pytest.raises(ValueError):
        AnalysisRequest(stock).validate_single_stock()


def test_settings():
    settings = WebSettings.from_env({"API_TOKEN": "private"})
    assert "private" not in repr(settings)
    assert settings.concurrent_analyses == 3
    for name in ("MAX_CONCURRENT_ANALYSES", "JOB_TTL_SECONDS", "MAX_STREAM_SECONDS"):
        for value in ("0", "-1", "invalid"):
            with pytest.raises(ValueError, match=name):
                WebSettings.from_env({name: value})


@pytest.fixture
def local_jobs(monkeypatch):
    monkeypatch.setattr(server, "_jobs", {})
    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "MAX_CONCURRENT_ANALYSES", 1)
    monkeypatch.setenv("LLM_A_API_KEY", "offline")


def test_last_slot_is_atomic(local_jobs):
    barrier = threading.Barrier(12)

    def attempt(_):
        barrier.wait(timeout=5)
        return server._new_job(limit=1)

    with ThreadPoolExecutor(12) as pool:
        results = list(pool.map(attempt, range(12)))
    assert sum(r is not None for r in results) == 1


def test_cancellation_holds_slot_until_exit(local_jobs, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        started.set()
        assert release.wait(timeout=5)
        return WorkingMemory()

    monkeypatch.setattr(server, "execute_analysis", blocked)
    with TestClient(server.app) as client, ThreadPoolExecutor(1) as pool:
        path = "/api/analyze?stock=600519"
        response = pool.submit(client.get, path)
        try:
            assert started.wait(timeout=3)
            jid = next(iter(server._jobs))
            assert client.get("/api/stop", params={"job_id": jid}).json()["cancelled"]
            assert "并发分析数已达上限" in client.get(path).text
            assert server._running_jobs_count() == 1
        finally:
            release.set()
        body = response.result(timeout=5).text
        assert "分析已取消" in body and "event: report_data" not in body
        assert server._running_jobs_count() == 0
        assert server._require_finished_job(jid) is None


def test_late_cancel_preserves_result(local_jobs):
    jid, job = server._new_job()
    job.update(running=False, report_text="report")
    job["result_holder"]["wm"] = WorkingMemory()
    with TestClient(server.app) as client:
        assert not client.get("/api/stop", params={"job_id": jid}).json()["cancelled"]
    assert server._require_finished_job(jid) is job


def test_batch_retains_six_digit_input_policy():
    request = AnalysisRequest(stock_code="830001")
    with pytest.raises(ValueError):
        request.validate_single_stock()


def test_cancelled_history():
    from src.application.history import outcome
    assert outcome(WorkingMemory(), True) == "cancelled"
    assert outcome(WorkingMemory(), False) == "failed"


def test_storage_failure_does_not_fall_back_to_sqlite():
    from src.utils import run_store

    store = Mock()
    store.save_run.side_effect = RuntimeError("offline")
    with pytest.raises(RuntimeError, match="分析历史保存失败"):
        execute_analysis(AnalysisRequest("600519"), history=store,
                         engine=Mock(return_value=WorkingMemory()))
    assert not run_store._DB_PATH.exists()


def test_account_settings_fail_closed(monkeypatch):
    from src.settings import accounts_enabled, web_origin
    monkeypatch.setenv("FINAGENT_AUTH_MODE","invalid")
    with pytest.raises(ValueError):
        accounts_enabled()
    monkeypatch.setenv("FINAGENT_AUTH_MODE","accounts")
    with pytest.raises(ValueError):
        accounts_enabled()
    monkeypatch.setenv("FINAGENT_ORIGIN","http://example.org")
    with pytest.raises(ValueError):
        web_origin()
