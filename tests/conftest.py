"""
共享测试 fixture。

核心隔离：akshare TTL 缓存目录重定向到每个测试独立的临时目录，
防止测试间的 mock 数据互相污染（也防止测试写坏真实 data/akshare_cache）。
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_akshare_cache(tmp_path, monkeypatch):
    from src.data_fetcher import akshare_fetcher as fetcher
    monkeypatch.setattr(fetcher, "_AK_CACHE_DIR", tmp_path / "ak_cache")
    # 与生产默认一致（24h）；需要关闭的测试自行把 TTL 设为 0
    monkeypatch.setattr(fetcher, "_AK_CACHE_TTL", 86400)


@pytest.fixture(autouse=True)
def _isolated_run_store(tmp_path, monkeypatch):
    """分析历史 SQLite 也隔离到临时目录（_output_node 会自动 save_run）。"""
    import src.utils.run_store as store
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "test_history.db")
    monkeypatch.delenv("FINAGENT_DATABASE_URL", raising=False)
    monkeypatch.delenv("FINAGENT_AUTH_MODE", raising=False)
