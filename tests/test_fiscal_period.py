"""Offline adversarial fiscal-year inputs. The frozen baseline remains untouched."""
import json
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest

from evals.baseline import ScriptedModel, graph, run_store, snapshot
from src.data_fetcher import akshare_fetcher as fetcher
from src.data_fetcher.period import HISTORIES, restrict_period
from src.graph.tools import (
    get_historical_comparison_tool,
    get_industry_benchmark_tool,
    source_data_context,
)
from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import FinancialStatement, KeyRatios
from src.tools import calculator


def test_filter_before_window_and_reuse_raw_cache(monkeypatch):
    periods = ["2028-12-31", "2022-12-31", "2019-12-31", "2025-12-31", "2020-12-31",
               "2021-12-31", "2022-09-30", None, "2018-12-31", "2022-12-31 00:00:00",
               "2027-12-31", "2026-12-31", "bad-12-31"]
    raw = pd.DataFrame({"报告期": periods, "营业总收入": [i * 1e8 for i in range(len(periods))]})
    for field in ("净利润", "净资产收益率", "销售毛利率", "销售净利率", "资产负债率"):
        raw[field] = 10
    original = raw.copy()
    monkeypatch.setattr(fetcher, "_cached_fetch", lambda *args: raw)
    with ThreadPoolExecutor(2) as pool:
        early, late = pool.map(lambda y: fetcher._fetch_historical("600000", y), ("2022", "2028"))
    for series in early:
        assert [r["year"] for r in series] == ["2019", "2020", "2021", "2022"]
    assert early[0][-1]["value"] == 9
    assert [r["year"] for r in late[0]] == ["2025", "2026", "2027", "2028"]
    pd.testing.assert_frame_equal(raw, original)


@pytest.mark.parametrize("request_year", ["2022", None])
def test_fetch_passes_resolved_year(monkeypatch, request_year):
    monkeypatch.setattr(fetcher, "_rate_limited", lambda fn, *args: fn(*args))
    monkeypatch.setattr(fetcher, "_detect_latest_year", lambda code: "2022")
    monkeypatch.setattr(fetcher, "_get_company_name", lambda code: "fixture")
    for name in ("core_fields", "income_statement", "balance_sheet", "cash_flow", "key_ratios", "industry"):
        monkeypatch.setattr(fetcher, "_fetch_" + name, lambda *args: None)
    raw = pd.DataFrame({"报告期": ["2022-12-31", "2023-12-31"], "营业总收入": [10e8, 9876e8]})
    monkeypatch.setattr(fetcher, "_cached_fetch", lambda *args: raw)
    result = fetcher.fetch_all("600000", request_year)
    assert result.extracted_data.history_revenue == [{"year": "2022", "value": 10}]


def test_all_prompts_and_stored_result_are_scoped(monkeypatch, tmp_path):
    wm = snapshot("future")
    for name in HISTORIES:
        setattr(wm.extracted_data, name, [{"year": "2023", "value": 9876},
                                         {"year": 2022, "value": 1}, {"value": 9876}])
    ed = wm.extracted_data
    ed.key_ratios = KeyRatios(year="2023", roe=9876)
    ed.income_statement = FinancialStatement(year="2023", revenue=9876)
    ed.peers = [{"name": "future", "year": "2023", "roe": 9876}]
    ed.industry_avg_roe = 9876
    prompts = []

    class Capture(ScriptedModel):
        def invoke(self, messages):
            prompts.append(" ".join(m.content for m in messages))
            return super().invoke(messages)

    a, b = Capture("normal"), Capture("normal", True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(graph, "create_llm_a", lambda cfg: a)
    monkeypatch.setattr(graph, "create_llm_b", lambda cfg: b)
    monkeypatch.setattr(run_store, "_DB_PATH", tmp_path / "runs.db")
    result = graph.run_analysis_on_wm(wm, AnalysisConfig(streaming_enabled=False))
    assert len(prompts) == 6 and len(a.calls) == 5 and b.calls == {"summary": 1}
    assert all("9876" not in msg.replace(",", "") and "2023:" not in msg for msg in prompts)
    stored = run_store.get_run(result.metadata.run_id)
    assert "9876" not in json.dumps(stored["json_data"]["extracted_data"])
    assert "未核验历史披露时点" in stored["report_md"]
    audit = stored["json_data"]["metadata"]["period_audit"]
    assert audit["history_years"] == ["2022"]
    assert all(audit["excluded"][field] == 2 for field in HISTORIES)
    assert result.extracted_data.income_statement is result.extracted_data.key_ratios is None
    assert ed.income_statement.revenue == 9876 and len(ed.history_revenue) == 3


@pytest.mark.parametrize("target", ["2021", "22", "2022-12", "0000"])
def test_invalid_or_conflicting_period_stops_before_analysis(target):
    with pytest.raises(ValueError):
        restrict_period(snapshot("normal"), target)


def test_tools_use_only_this_runs_peers_and_period(monkeypatch):
    def forbidden():
        pytest.fail("Undated industry cache accessed")

    monkeypatch.setattr(calculator, "_load_benchmark_config", forbidden)

    def run(year):
        wm = snapshot("normal")
        ed = wm.extracted_data
        ed.fiscal_year = year
        ed.industry_name = "fixture"
        ed.peers = [{"year": y, "roe": v} for y, v in
                    [("2022", .1), ("2022", .3), ("2023", .7), ("2023", .9), (None, 9876)]]
        scoped = restrict_period(wm, year).extracted_data
        with source_data_context({}, scoped):
            args = {"industry_name": "fixture", "metric": "roe"}
            benchmark = get_industry_benchmark_tool.invoke(args)
            assert benchmark["value"] == scoped.industry_avg_roe
            assert "error" in get_industry_benchmark_tool.invoke(dict(args, metric="eps"))
            history = get_historical_comparison_tool.invoke({
                "history_data": [{"year": y, "value": 1} for y in ("2021", "2022", "2023")],
                "metric_name": "revenue",
            })
            return benchmark["value"], history["data_points"][-1]["year"]

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(run, ["2022", "2023"])) == [(.2, "2022"), (.8, "2023")]


def test_frozen_company_snapshots_ignore_later_observations():
    from evals.annual import KEYS, sample
    from src.data_fetcher.adapter import DIMENSION_CONTEXT_BUILDERS

    assert len(KEYS) == 6
    for code, year in KEYS:
        original = sample(code, year)
        poisoned = sample(code, year)
        for field in HISTORIES:
            getattr(poisoned.extracted_data, field).append({"year": str(year + 1), "value": 9876})
        clean = restrict_period(poisoned, str(year))
        assert clean.extracted_data == original.extracted_data
        for builder in DIMENSION_CONTEXT_BUILDERS.values():
            assert builder(clean) == builder(original)
