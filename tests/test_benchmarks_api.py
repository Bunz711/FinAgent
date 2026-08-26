"""
行业基准管理 API + calculator 删除功能测试。

覆盖：
- calculator.delete_benchmark_industry
- GET/POST/DELETE /api/benchmarks 端点（隔离的临时缓存文件）
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

import src.tools.calculator as calc_mod

web_server = pytest.importorskip("web.server")
from fastapi.testclient import TestClient  # noqa: E402

import web.server as server  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_benchmark(tmp_path, monkeypatch):
    """基准缓存文件隔离到临时目录。"""
    tmp = tmp_path / "industry_benchmarks.json"
    monkeypatch.setattr(calc_mod, "_BENCHMARK_FILE", tmp)
    monkeypatch.setattr(calc_mod, "_BENCHMARK_CACHE", None)


class TestDeleteBenchmark:
    def test_delete_existing(self, _isolated_benchmark):
        calc_mod.update_benchmark_config("白酒", {"roe": 0.25})
        assert calc_mod.delete_benchmark_industry("白酒") is True
        assert "白酒" not in calc_mod.load_benchmark_cache_info()

    def test_delete_missing_returns_false(self, _isolated_benchmark):
        assert calc_mod.delete_benchmark_industry("不存在行业") is False


class TestBenchmarksAPI:
    def test_crud_roundtrip(self, _isolated_benchmark):
        client = TestClient(server.app)

        # 初始为空
        r = client.get("/api/benchmarks")
        assert r.status_code == 200
        assert r.json()["industries"] == {}

        # 创建
        r = client.post("/api/benchmarks/白酒", json={"metrics": {"roe": 0.25}})
        assert r.status_code == 200

        # 列表可见
        r = client.get("/api/benchmarks")
        assert r.json()["industries"]["白酒"]["roe"] == 0.25

        # 更新（合并）
        r = client.post("/api/benchmarks/白酒", json={"metrics": {"gross_margin": 0.7}})
        assert r.status_code == 200
        info = calc_mod.load_benchmark_cache_info()
        assert info["白酒"]["roe"] == 0.25
        assert info["白酒"]["gross_margin"] == 0.7

        # 删除
        r = client.delete("/api/benchmarks/白酒")
        assert r.status_code == 200
        r = client.get("/api/benchmarks")
        assert "白酒" not in r.json()["industries"]

    def test_invalid_metric_rejected(self, _isolated_benchmark):
        client = TestClient(server.app)
        r = client.post("/api/benchmarks/白酒", json={"metrics": {"hack": 1.0}})
        assert r.status_code == 400  # 非白名单指标被拒绝

    def test_invalid_number_rejected(self, _isolated_benchmark):
        client = TestClient(server.app)
        r = client.post("/api/benchmarks/白酒", json={"metrics": {"roe": "abc"}})
        assert r.status_code == 400

    def test_delete_missing_returns_404(self, _isolated_benchmark):
        client = TestClient(server.app)
        r = client.delete("/api/benchmarks/不存在")
        assert r.status_code == 404
