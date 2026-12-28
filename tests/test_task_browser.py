"""Optional loopback browser acceptance test. No external requests or provider credentials."""
import socket
import threading
import time

import pytest
import uvicorn
from sqlalchemy import text

from src.storage.dispatch import TaskQueue
from src.worker import consume
from tests.test_dispatch import simulated
from tests.test_postgres import cluster, members, pg  # noqa: F401

playwright = pytest.importorskip("playwright.sync_api")


def test_account_web_replay(pg, members, monkeypatch):
    from web import server, tasks
    pw, (alice, _) = members
    q = TaskQueue(pg)
    original = tasks._stream
    disconnected = threading.Event()

    async def drop_once(*args):
        async for frame in original(*args):
            yield frame
            if '"running"' in frame and not disconnected.is_set():
                disconnected.set()
                return

    monkeypatch.setattr(tasks, "_stream", drop_once)
    with socket.socket() as sock, playwright.sync_playwright() as runtime:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        monkeypatch.setenv("FINAGENT_ORIGIN", origin)
        config = uvicorn.Config(server.app, log_level="error", access_log=False, timeout_graceful_shutdown=2)
        service = uvicorn.Server(config)
        thread = threading.Thread(target=service.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if service.started:
                    break
                time.sleep(0.05)
            assert service.started
            browser = runtime.chromium.launch()
            page = browser.new_page()
            page.set_default_timeout(12000)
            errors, requests = [], []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("request", lambda req: requests.append((req.method, req.url.removeprefix(origin))))
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin+"/")
                       else route.abort())
            page.goto(origin)
            page.fill("#username", alice.username)
            page.fill("#password", pw)
            page.click("#loginForm button")
            page.click("#btnAnalyze")
            page.wait_for_selector("#dimensionStatus:text-is('已排队，等待 Worker')")
            page.reload()
            page.wait_for_selector("#dimensionStatus:text-is('已排队，等待 Worker')")
            claim = q.claim("browser")
            assert claim and disconnected.wait(6)
            page.wait_for_event("request", predicate=lambda r: "/events?after=2" in r.url)
            assert consume(q, claim, engine=simulated)
            page.wait_for_selector("#reportPanel", state="visible")
            assert page.inner_text("#connectionLabel") == "完成"
            assert requests.count(("POST", "/api/v1/tasks")) == 1
            assert not any("/api/analyze" in url for _, url in requests)
            with page.expect_download() as info:
                page.click("button[onclick='App.downloadJSON()']")
            assert info.value.suggested_filename.endswith(".json")
            # Commit a new task but lose the POST response. A manual retry must reuse its key.
            keys = []

            def lose_ack(route):
                keys.append(route.request.headers["idempotency-key"])
                if len(keys) == 1:
                    assert route.fetch().status == 202
                    route.abort()
                else:
                    route.continue_()

            page.route(origin + "/api/v1/tasks", lose_ack)
            page.click("#btnAnalyze")
            page.wait_for_selector("#connectionLabel:text-is('提交未确认，请用相同参数重试')")
            page.reload()
            page.wait_for_selector("#connectionLabel:text-is('提交未确认，点击开始重试')")
            page.click("#btnAnalyze")
            page.wait_for_selector("#dimensionStatus:text-is('已排队，等待 Worker')")
            assert len(keys) == 2 and keys[0] == keys[1]
            page.click("#btnStop")
            page.wait_for_selector("#connectionLabel:text-is('已取消')")
            assert not errors
            with pg.connect() as db:
                assert db.scalar(text("SELECT count(*) FROM tasks")) == 2
                assert db.scalar(text("SELECT count(*) FROM attempts")) == 1
                assert db.scalar(text("SELECT count(*) FROM runs")) == 1
                assert db.scalar(text("SELECT count(*) FROM tasks WHERE status='cancelled'")) == 1
            # Route a real UI question through a mocked model and the production Worker.
            from evals.evidence import linked_sample
            from src.graph import agents, graph
            from tests.test_phase42 import Model
            monkeypatch.setenv("LLM_A_API_KEY", "test")
            monkeypatch.setattr(graph, "fetch_all", lambda code, year: linked_sample(code, int(year)))
            monkeypatch.setattr(agents, "create_llm_a", lambda config: Model())
            page.unroute(origin + "/api/v1/tasks")
            page.fill("#fiscalYear", "2024")
            page.fill("#question", "基本每股收益是多少？")
            page.click("#btnAnalyze")
            page.wait_for_selector("#dimensionStatus:text-is('已排队，等待 Worker')")
            claim = q.claim("browser")
            assert claim.request.question == "基本每股收益是多少？"
            assert consume(q, claim)
            page.wait_for_selector("#briefText", state="visible")
            assert "基本每股收益" in page.inner_text("#briefText")
            assert not page.is_visible("#kpiRow")
            page.fill("#question", "")
            # No Worker polling. The live SSE hint follows policy changes, then Web expires the task.
            with pg.begin() as db:
                db.execute(text("UPDATE model_policy SET blocked_until=now()+interval '1 minute'"))
            page.click("#btnAnalyze")
            page.wait_for_selector("#dimensionStatus:text-is('已排队，等待模型服务恢复')")
            with pg.begin() as db:
                db.execute(text("UPDATE model_policy SET blocked_until=NULL,rpm=1"))
                db.execute(text("""
                    INSERT INTO model_calls(id,owner_id,analysis_id,model,lease_until,outcome)
                    VALUES (gen_random_uuid(),:owner,gen_random_uuid(),'fixture',now(),'ok')
                """), {"owner": alice.id})
            page.wait_for_selector("#dimensionStatus:text-is('已排队，等待模型请求额度')")
            with pg.begin() as db:
                db.execute(text("UPDATE tasks SET queue_deadline_at=now() WHERE status='queued'"))
            page.wait_for_selector("#connectionLabel:text-is('排队超时，请重新提交')")
            assert not errors
            browser.close()
        finally:
            service.should_exit = True
            thread.join(6)
