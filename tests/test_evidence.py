"""Offline checks for document lineage, live provider mappings and run ownership."""
from copy import deepcopy

import pandas as pd
import pytest

from evals.baseline import snapshot
from evals.evidence import benchmark, linked_sample
from src.application.analysis import AnalysisRequest
from src.data_fetcher import akshare_fetcher as fetcher
from src.data_fetcher.period import restrict_period
from src.output.report_generator import render_markdown_report
from src.storage.dispatch import TaskQueue
from src.worker import consume
from tests import test_postgres as fixtures
from tests.test_dispatch import simulated
from tests.test_postgres import browser, sign_in

cluster, pg, members = fixtures.cluster, fixtures.pg, fixtures.members


def test_frozen_cells_and_growth():
    result = benchmark()
    assert result["linked"] == result["present"] == 42
    assert len(result["reports"]) == 6
    for report in result["reports"]:
        records = report["evidence"]
        assert len(records) == 7
        for field in ("revenue", "net_profit"):
            node = records[field + "_yoy"]
            a, b = node["inputs"]
            assert a == records[field] and a["document"]["report_year"] == "2024"
            assert b["period"] == f"{report['year'] - 1}-12-31"
            assert node["value"] == pytest.approx(a["value"] / b["value"] - 1)
            assert a["disclosure_date"] is None
    wm = linked_sample("000333", 2023)
    item = wm.metadata.evidence["revenue"]
    assert item["raw_unit"] == "千元" and item["multiplier"] == 1e-5
    assert item["document"]["path_date"] == "2025-03-29"
    report = render_markdown_report(wm)
    assert "1222951198.PDF#page=4" in report and "已关联 7 / 7" in report


@pytest.mark.parametrize("key,bad", [("period", "2024-12-31"), ("stock_code", "000333"),
                                     ("raw_unit", "千元"), ("multiplier", .1),
                                     ("raw", "0"), ("document", {}), ("disclosure_date", "2023-12-31")])
def test_invalid_or_stale_source_is_excluded(key, bad):
    wm = linked_sample("600519", 2023)
    wm.metadata.evidence["revenue"][key] = bad
    checked = restrict_period(wm, "2023")
    assert "revenue" not in checked.metadata.evidence
    assert "revenue_yoy" not in checked.metadata.evidence
    assert checked.metadata.evidence_audit["linked"] == 5


def test_core_edit_invalidates_dependent_growth():
    wm = linked_sample("600519", 2023)
    wm.extracted_data.core.revenue += 1
    checked = restrict_period(wm, "2023")
    assert set(checked.metadata.evidence_audit["rejected"]) == {"revenue", "revenue_yoy"}


def test_missing_and_corrupt_derived_inputs():
    wm = linked_sample("002594", 2024)
    wm.metadata.evidence["revenue_yoy"]["inputs"][1]["raw"] = "0"
    wm.metadata.evidence["net_profit_yoy"]["formula"] = "current + previous"
    checked = restrict_period(wm, "2024")
    assert set(checked.metadata.evidence_audit["rejected"]) == {"revenue_yoy", "net_profit_yoy"}
    assert restrict_period(snapshot("normal"), "2022").metadata.evidence_audit["linked"] == 0


def test_provider_core_aliases_and_units(monkeypatch):
    raw = {
        "ths_abstract_600519": {"报告期": "2023-12-31", "营业总收入": "123.4亿", "净利润": "30000万",
                                "净资产收益率": "0.5%", "基本每股收益": 4, "销售净利率": .2, "资产负债率": 40,
                                "营业收入同比增长率": -2, "净利润同比增长率": "3%", "市盈率(TTM)": 15},
        "analysis_indicator_600519_2023": {"日期": "2023-09-30", "销售毛利率(%)": 38, "流动比率": 2},
        "stock_cash_flow_sheet_by_report_em_SH600519": {"REPORT_DATE": "2023-12-31", "NETCASH_OPERATE": 7e8},
    }
    monkeypatch.setattr(fetcher, "_cached_fetch", lambda key, *a, **kw: pd.DataFrame([raw[key]]))
    monkeypatch.setattr(fetcher, "_get_company_name", lambda code: "fixture")
    monkeypatch.setattr(fetcher, "_rate_limited", lambda fn, *args: fn(*args))
    for name in ("income_statement", "balance_sheet", "key_ratios", "industry"):
        monkeypatch.setattr(fetcher, "_fetch_" + name, lambda *args: None)
    wm = restrict_period(fetcher.fetch_all("600519", "2023"), "2023")
    e = wm.metadata.evidence
    assert len(e) == 12 and all(r["kind"] == "provider" and not r["document"] for r in e.values())
    assert e["revenue"]["value"] == 123.4 and e["net_profit"]["value"] == 3
    assert e["roe"]["value"] == .005 and e["net_margin"]["value"] == .2
    assert e["operating_cash_flow"]["column"] == "NETCASH_OPERATE"
    assert e["gross_margin"]["period"] == "2023-09-30"
    assert e["revenue_yoy"]["column"] == "营业收入同比增长率"


def test_owner_export_preserves_lineage(pg, members):
    pw, (alice, bob) = members
    q = TaskQueue(pg)
    task = q.submit(alice.id, "lineage", AnalysisRequest("600519", year="2023"))
    wm = linked_sample("600519", 2023)
    expected = deepcopy(wm.metadata.evidence)

    def compute(**kwargs):
        ready = simulated()
        wm.dimension_results, wm.fact_check = ready.dimension_results, ready.fact_check
        return wm

    assert consume(q, q.claim("test"), engine=compute)
    path = f"/api/v1/tasks/{task}/export/"
    with browser() as client:
        sign_in(client, bob.username, pw)
        assert client.get(path + "json").status_code == 404
        sign_in(client, alice.username, pw)
        assert client.get(path + "json").json()["metadata"]["evidence"] == expected
        assert "1222993920.PDF#page=5" in client.get(path + "markdown").text
