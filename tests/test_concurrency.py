"""
FinAgent 并发压测与并发正确性测试。

覆盖（v4.0.1 并发改造 + 加固后的关键风险点）：
1. LangGraph 缓存编译图（_get_graph 单例）被多个分析并发 invoke 的安全性 —— 最大未知数
2. 5 维度并行下的 wm.total_tokens 累加无竞态（_TOKEN_LOCK 集成验证）
3. source_data_context（ContextVar）在并发线程间的隔离
4. Web job 层：注册表并发安全、并发上限、取消隔离、TTL GC
5. Web 多 job 并发分析（ASGITransport + SSE），验证结果按 job 隔离

所有 LLM 调用均 mock，不消耗真实 API Key。
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from langchain_core.messages import AIMessage
from unittest.mock import patch

from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import WorkingMemory

from tests.test_pipeline_smoke import _make_wm_with_data


# ═══════════════════════════════════════════════════════════════════
# Mock 基础设施
# ═══════════════════════════════════════════════════════════════════

class _FakeSubgraph:
    """模拟 LLM 子图：固定返回一份维度 JSON。"""

    def __init__(self, data: dict):
        self.data = data

    def invoke(self, state: dict) -> dict:
        content = json.dumps(self.data, ensure_ascii=False)
        msg = AIMessage(
            content=content,
            response_metadata={
                "token_usage": {"prompt_tokens": 100, "completion_tokens": 50,
                                "total_tokens": 150},
            },
        )
        return {"messages": [msg], "round_count": 0, "wrap_count": 0}


def _dim_response(dimension: str) -> dict:
    return {
        "dimension": dimension,
        "summary": f"{dimension} summary",
        "key_metrics": [
            {"name": "ROE", "field": "roe", "value": 0.253, "unit": "%"},
        ],
        "key_findings": [f"{dimension} finding 1"],
        "risk_flags": [],
        "sentiment": "positive",
        "confidence": 0.85,
    }


def _synthesis_response() -> dict:
    return {
        "overall_sentiment": "positive", "overall_confidence": 0.8,
        "one_line_summary": "ok", "core_insight": "ok",
        "ranked_risks": [], "key_strengths": [], "key_weaknesses": [],
        "fact_check_note": "核验通过",
    }


def _fake_fetch_all(stock_code: str, year=None) -> WorkingMemory:
    """按股票代码返回不同数据的 fetch 替身（用于验证结果隔离）。"""
    wm = _make_wm_with_data()
    wm.extracted_data.stock_code = stock_code
    wm.extracted_data.company_name = f"公司{stock_code}"
    wm.report_meta.stock_code = stock_code
    return wm


def _install_mocks(monkeypatch):
    """给 analyze_with_langgraph 装上全套 mock。"""
    monkeypatch.setenv("LLM_A_API_KEY", "sk-test-a")
    monkeypatch.setenv("LLM_B_API_KEY", "sk-test-b")
    monkeypatch.setattr("src.graph.graph.fetch_all", _fake_fetch_all)
    monkeypatch.setattr(
        "src.graph.agents._make_agent_subgraph",
        lambda config, llm, with_tools=True: _FakeSubgraph(_dim_response("growth")),
    )
    # synthesis 也走同一 subgraph（内容不影响本套件断言）
    return monkeypatch


# ═══════════════════════════════════════════════════════════════════
# 1. LangGraph 缓存编译图并发 invoke 安全（最大风险点）
# ═══════════════════════════════════════════════════════════════════

class TestGraphConcurrentInvoke:
    def test_8_concurrent_analyses_isolated(self, monkeypatch):
        """8 个分析并发 invoke 同一个缓存编译图：无异常 + 结果按 stock 隔离。"""
        _install_mocks(monkeypatch)
        stocks = ["600519", "000858", "300750", "601318",
                  "000001", "600036", "002594", "688111"]

        def run(stock: str) -> WorkingMemory:
            wm = analyze_with_langgraph(
                config=AnalysisConfig(streaming_enabled=False), stock_code=stock)
            return wm

        from src.graph import analyze_with_langgraph
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(run, s): s for s in stocks}
            for fut, stock in futures.items():
                wm = fut.result(timeout=60)
                # 结果隔离：每个 wm 只包含自己股票的数据
                assert wm.extracted_data.stock_code == stock
                assert wm.extracted_data.company_name == f"公司{stock}"
                assert wm.stage == "OUTPUT"
                assert len(wm.dimension_results) >= 1

    def test_repeated_concurrent_waves(self, monkeypatch):
        """连续 3 波、每波 6 并发（共 18 次分析）：验证编译图复用下无状态串扰。"""
        _install_mocks(monkeypatch)
        from src.graph import analyze_with_langgraph
        for wave in range(3):
            stocks = [f"6005{wave}{i}" for i in range(6)]
            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(
                    lambda s: analyze_with_langgraph(
                        config=AnalysisConfig(streaming_enabled=False), stock_code=s),
                    stocks,
                ))
            for wm, s in zip(results, stocks):
                assert wm.extracted_data.stock_code == s


# ═══════════════════════════════════════════════════════════════════
# 2. 5 维度并行下 token 累加无竞态
# ═══════════════════════════════════════════════════════════════════

class TestTokenAccumulation:
    def test_total_tokens_consistent_across_runs(self, monkeypatch):
        """mock 下每次分析固定 150 tokens/维度调用：多次运行 total_tokens 应一致
        （若 _TOKEN_LOCK 有竞态，会出现丢累加导致的值漂移）。"""
        _install_mocks(monkeypatch)
        from src.graph import analyze_with_langgraph

        values = set()
        for _ in range(12):
            wm = analyze_with_langgraph(
                config=AnalysisConfig(streaming_enabled=False), stock_code="600519")
            values.add(wm.total_tokens)
            assert wm.total_tokens > 0
        # 12 次运行 token 总数应完全相同
        assert len(values) == 1, f"token 统计漂移: {values}"


# ═══════════════════════════════════════════════════════════════════
# 3. ContextVar 源数据在并发线程间隔离
# ═══════════════════════════════════════════════════════════════════

class TestContextVarIsolation:
    def test_validate_tool_isolated_per_thread(self):
        """8 线程各自注入不同源数据，validate 工具必须读到各自的值。"""
        from src.graph.tools import source_data_context, validate_financial_number_tool

        results: dict[int, bool] = {}
        lock = threading.Lock()

        def worker(i: int):
            with source_data_context({"core.revenue": float(i * 100)}):
                r = validate_financial_number_tool.invoke(
                    {"claimed_value": float(i * 100), "field_path": "core.revenue"})
                with lock:
                    results[i] = r["valid"]

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(worker, range(8)))

        assert len(results) == 8
        assert all(results.values()), "ContextVar 源数据在并发下发生串扰"

    def test_context_reset_after_use(self):
        """contextmanager 退出后源数据应复位，不泄漏到后续调用。"""
        from src.graph.tools import source_data_context, validate_financial_number_tool

        with source_data_context({"core.revenue": 100.0}):
            pass
        r = validate_financial_number_tool.invoke(
            {"claimed_value": 100.0, "field_path": "core.revenue"})
        # 默认空 ContextVar → 找不到字段 → 返回 error
        assert "error" in r


# ═══════════════════════════════════════════════════════════════════
# 4. Web job 层并发（fastapi 已安装）
# ═══════════════════════════════════════════════════════════════════

web_server = pytest.importorskip("web.server")


@pytest.fixture(autouse=True)
def _isolated_jobs():
    """Web 测试共用全局 _jobs 注册表，每个测试前后清空防串扰。"""
    from web.server import _jobs, _jobs_lock
    with _jobs_lock:
        _jobs.clear()
    yield
    with _jobs_lock:
        _jobs.clear()


class TestWebJobRegistry:
    def test_registry_concurrent_create_and_gc(self):
        """50 线程并发新建 job + 随机读取/清理：无异常、注册表一致。"""
        from web.server import _gc_jobs_locked, _get_job, _jobs, _jobs_lock, _new_job

        ids = []

        def worker(_):
            jid, _job = _new_job()
            ids.append(jid)
            _get_job(jid)
            with _jobs_lock:
                _gc_jobs_locked()

        with ThreadPoolExecutor(max_workers=10) as pool:
            list(pool.map(worker, range(50)))

        assert len(ids) == 50
        # 全部还在（running=True 不会被 GC）
        assert len(_jobs) >= 50

    def test_ttl_gc_removes_finished_jobs(self, monkeypatch):
        """非运行中的过期 job 被 GC 清理。"""
        import web.server as server
        monkeypatch.setattr(server, "JOB_TTL_SECONDS", 0)

        jid, job = server._new_job()
        job["running"] = False
        job["last_access"] = time.time() - 10  # 已过期

        server._new_job()  # 触发 GC
        assert server._get_job(jid) is None

    def test_cancel_isolation(self):
        """取消一个 job 不影响其他 job 的 cancel_event。"""
        from web.server import _new_job

        jid_a, job_a = _new_job()
        jid_b, job_b = _new_job()
        job_a["cancel_event"].set()
        assert job_a["cancel_event"].is_set()
        assert not job_b["cancel_event"].is_set()


class TestWebAnalyzeConcurrency:
    def test_concurrency_limit_rejects_overflow(self, monkeypatch):
        """并发满（MAX_CONCURRENT_ANALYSES=3）时第 4 个请求被拒绝。"""
        import web.server as server
        from fastapi.testclient import TestClient

        monkeypatch.setenv("LLM_A_API_KEY", "sk-a")
        monkeypatch.setenv("LLM_B_API_KEY", "sk-b")

        # 手工塞满 running job
        for _ in range(server.MAX_CONCURRENT_ANALYSES):
            server._new_job()  # running=True

        client = TestClient(server.app)
        with client.stream("GET", "/api/analyze?stock=600519") as resp:
            body = "".join(resp.iter_text())
        assert "并发分析数已达上限" in body

    def test_parallel_analyses_isolated(self, monkeypatch):
        """2 个 /api/analyze 并发（ASGITransport + SSE）：各自返回自己的股票结果。"""
        import httpx
        from httpx import ASGITransport

        import web.server as server
        from src.models.working_memory import WorkingMemory

        monkeypatch.setenv("LLM_A_API_KEY", "sk-a")
        monkeypatch.setenv("LLM_B_API_KEY", "sk-b")

        def fake_analyze(config=None, stock_code=None, year=None, **kw) -> WorkingMemory:
            wm = _fake_fetch_all(stock_code)
            wm.stage = "OUTPUT"
            return wm

        with patch("src.graph.analyze_with_langgraph", fake_analyze):
            async def run(stock: str) -> str:
                transport = ASGITransport(app=server.app)
                async with httpx.AsyncClient(transport=transport,
                                             base_url="http://test") as client:
                    async with client.stream("GET", f"/api/analyze?stock={stock}") as resp:
                        text = "".join([s async for s in resp.aiter_text()])
                return text

            import asyncio

            async def _main():
                return await asyncio.gather(run("600519"), run("000858"))

            r1, r2 = asyncio.run(_main())

        # 两个流都完成且各自包含自己的股票代码
        assert '"stock_code": "600519"' in r1
        assert '"stock_code": "000858"' in r2
        assert '"stock_code": "000858"' not in r1
        assert '"stock_code": "600519"' not in r2

    def test_stop_requires_job_id(self, monkeypatch):
        """/api/stop 不带 job_id 返回 404（不再 fallback 到最新 job）。"""
        import web.server as server
        from fastapi.testclient import TestClient

        monkeypatch.setenv("LLM_A_API_KEY", "sk-a")
        client = TestClient(server.app)
        resp = client.get("/api/stop")
        assert resp.status_code == 404
