"""
akshare TTL 缓存测试（功能 v4.0.1+）。

验证 _cached_fetch 的命中/过期/关闭/失败不缓存行为，
以及 _fetch_core_fields 集成层的缓存生效（第二次调用不触发 ak 网络请求）。
"""
from __future__ import annotations

import time

import pandas as pd
import pytest

from src.data_fetcher import akshare_fetcher as fetcher
# 缓存目录隔离由 tests/conftest.py 的 autouse fixture 统一处理


class TestCachedFetch:
    def test_second_call_hits_cache(self):
        """同 key 第二次调用命中缓存，fetch_fn 只执行一次。"""
        calls = {"n": 0}

        def fetch_fn():
            calls["n"] += 1
            return pd.DataFrame({"a": [1]})

        r1 = fetcher._cached_fetch("k1", fetch_fn)
        r2 = fetcher._cached_fetch("k1", fetch_fn)
        assert calls["n"] == 1
        assert r1.equals(r2)

    def test_different_keys_do_not_share(self):
        """不同 key 互不干扰。"""
        calls = {"n": 0}

        def fetch_fn():
            calls["n"] += 1
            return pd.DataFrame({"a": [calls["n"]]})

        r1 = fetcher._cached_fetch("k_a", fetch_fn)
        r2 = fetcher._cached_fetch("k_b", fetch_fn)
        assert calls["n"] == 2
        assert r1["a"].iloc[0] == 1
        assert r2["a"].iloc[0] == 2

    def test_cache_disabled_when_ttl_zero(self, monkeypatch):
        """TTL=0 关闭缓存：每次都执行 fetch_fn。"""
        monkeypatch.setattr(fetcher, "_AK_CACHE_TTL", 0)
        calls = {"n": 0}

        def fetch_fn():
            calls["n"] += 1
            return pd.DataFrame({"a": [1]})

        fetcher._cached_fetch("k", fetch_fn)
        fetcher._cached_fetch("k", fetch_fn)
        assert calls["n"] == 2

    def test_cache_expired_re_fetches(self, monkeypatch):
        """超过 TTL 后重新拉取（把文件 mtime 改成很久以前模拟过期）。"""
        monkeypatch.setattr(fetcher, "_AK_CACHE_TTL", 3600)
        calls = {"n": 0}

        def fetch_fn():
            calls["n"] += 1
            return pd.DataFrame({"a": [1]})

        fetcher._cached_fetch("k", fetch_fn)
        # 把缓存文件时间戳改到 TTL 之前
        p = fetcher._AK_CACHE_DIR / "k.pkl"
        old = time.time() - 7200
        import os
        os.utime(p, (old, old))

        fetcher._cached_fetch("k", fetch_fn)
        assert calls["n"] == 2

    def test_failure_not_cached(self):
        """fetch_fn 抛异常：不写缓存，下次仍尝试拉取。"""
        calls = {"n": 0}

        def fetch_fn():
            calls["n"] += 1
            raise RuntimeError("network down")

        with pytest.raises(RuntimeError):
            fetcher._cached_fetch("k", fetch_fn)
        with pytest.raises(RuntimeError):
            fetcher._cached_fetch("k", fetch_fn)
        assert calls["n"] == 2
        assert not (fetcher._AK_CACHE_DIR / "k.pkl").exists()


class TestFetchCoreFieldsCache:
    def test_second_analysis_no_network(self, monkeypatch):
        """同一股票两次 _fetch_core_fields：第二次不触发 ak 调用（命中缓存）。"""
        calls = {"n": 0}

        def fake_abstract(symbol, indicator):
            calls["n"] += 1
            return pd.DataFrame([
                {"报告日期": "2024-12-31", "营业总收入": "1505.60亿",
                 "净资产收益率": 32.2, "销售毛利率": 91.8},
            ])

        monkeypatch.setattr(fetcher.ak, "stock_financial_abstract_ths", fake_abstract)
        monkeypatch.setattr(fetcher.ak, "stock_financial_analysis_indicator",
                            lambda symbol, start_year: pd.DataFrame())

        core1 = fetcher._fetch_core_fields("600519", "2024")
        core2 = fetcher._fetch_core_fields("600519", "2024")

        assert calls["n"] == 1  # 第二次命中缓存
        assert core1.revenue == core2.revenue
        assert core1.roe == core2.roe

    def test_different_stocks_fetch_separately(self, monkeypatch):
        """不同股票不共享缓存。"""
        calls = {"n": 0}

        def fake_abstract(symbol, indicator):
            calls["n"] += 1
            code = str(symbol)
            return pd.DataFrame([
                {"报告日期": "2024-12-31", "营业总收入": f"{code}00.00亿",
                 "净资产收益率": 10.0},
            ])

        monkeypatch.setattr(fetcher.ak, "stock_financial_abstract_ths", fake_abstract)
        monkeypatch.setattr(fetcher.ak, "stock_financial_analysis_indicator",
                            lambda symbol, start_year: pd.DataFrame())

        fetcher._fetch_core_fields("600519", "2024")
        fetcher._fetch_core_fields("000858", "2024")
        assert calls["n"] == 2
