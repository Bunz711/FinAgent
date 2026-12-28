import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from evals.phase35.claims import FIXTURE
from evals.phase35.generate import sample
from evals.phase36 import run
from src.graph.contextual import recover
from src.graph.narrative import WITHHELD, staged_review
from src.models.analysis_context import AnalysisConfig
from src.output.excel_exporter import generate_excel_report
from src.output.report_generator import render_markdown_report

PAIR = "净利润862.28亿元，经营现金流924.64亿元。"
RATIO = "二者比值约1.07倍。"


@pytest.fixture
def wm(monkeypatch):
    monkeypatch.delenv("FINAGENT_CLAIM_REVIEW", raising=False)
    return sample("600519", 2024)


def publish(wm, text):
    draft = dict(core_insight=text)
    return staged_review(wm, AnalysisConfig(), draft, contextual=True).synthesis(draft)[
        "core_insight"
    ]


def test_context_and_operand_provenance(wm):
    result = publish(wm, PAIR + RATIO)
    assert result.startswith(PAIR) and "覆盖率为1.07倍" in result
    audit = wm.metadata.narrative_audit
    fact = audit["repairs"][0]["facts"][0]
    assert fact["context"] == "previous" and fact["formula"] == "operating_cash_flow/net_profit"
    assert [r["source"] for r in fact["inputs"]] == ["core", "core"]
    assert audit["withheld"] == 1
    assert publish(wm, RATIO) == WITHHELD
    assert "1.07" not in publish(wm, PAIR + "资产情况。" + RATIO)
    assert "1.07" not in publish(wm, PAIR + "净利润999亿元。" + RATIO)


@pytest.mark.parametrize(
    "bad",
    [
        "子公司",
        "2025年",
        "2023年",
        "假设",
        "预计",
        "扣非",
        "三季度",
        "外币",
        "上年",
        "行业平均",
        "海外",
        "投资活动",
        "境外",
        "营业利润",
    ],
)
def test_reject_contaminated_context(wm, bad):
    assert not recover(wm, RATIO, bad + PAIR)
    assert not recover(wm, bad + PAIR[:-1] + "，" + RATIO)


@pytest.mark.parametrize(
    "text",
    [
        "净利润862.28亿元，经营现金流1亿元，二者比值约1.07倍。",
        "净利润862.28亿元，经营现金流924.64亿元，营收1708.99亿元，二者比值约1.07倍。",
        "净利润862.28亿元，经营现金流924.64亿元，二者比值约107倍。",
        "2022-2025年营收CAGR为17.35%。",
        "2022-2024年三年营收CAGR为17.35%。",
        "2022-2024年净利润CAGR为17.35%。",
        "营收CAGR为17.35%。",
        "2022-2024年营收CAGR为17.5%。",
        "预计两年营收CAGR为17.35%。",
        "营收1708.99亿元，净利润999亿元，未来有望增长。",
    ],
)
def test_wrong_period_scope_or_units(wm, text):
    assert recover(wm, text) == []


def test_rejected_or_conflicting_evidence(wm):
    wm.metadata.evidence_audit["rejected"] = ["net_profit"]
    assert not recover(wm, RATIO, PAIR)
    wm.metadata.evidence_audit["rejected"] = []
    wm.extracted_data.history_revenue.append(dict(year="2022", value=12))
    assert not recover(wm, "两年营收CAGR为17.35%。")
    wm.extracted_data.core.net_profit = 0
    assert not recover(wm, "净现比为1.07倍。")


def test_mixed_sentence_rebuild_and_exports(wm, tmp_path):
    text = "营收1708.99亿元，净利润9876.54亿元，盈利爆发。"
    assert publish(wm, text) == "2024年营业收入为1708.99亿元。"
    assert "9876.54" not in str(wm.to_dict())
    assert "可独立复算" in render_markdown_report(wm)
    path = tmp_path / "review.xlsx"
    generate_excel_report(wm, str(path))
    book = load_workbook(path, read_only=True)
    values = str([r for sheet in book for r in sheet.values])
    book.close()
    assert "局部修复位置" in values and "revenue@2024" in values and "9876.54" not in values


def test_same_paragraph_cagr_no_sibling_leak(wm):
    text = "2022-2024年营收CAGR为17.35%、净利CAGR为99.91%，无风险。"
    result = publish(wm, text)
    assert "17.35%" in result and "99.91" not in result and "无风险" not in result


def test_paired_and_template_regression(monkeypatch):
    monkeypatch.delenv("FINAGENT_CLAIM_REVIEW", raising=False)
    report = run()
    archive = Path(__file__).resolve().parents[1] / "docs/architecture/phase-3.6/replay.json"
    assert report == json.loads(archive.read_text())
    assert len(report["decisions"]) == 230
    assert not any(
        r["after"] != "blocked" and r["gold"] != "supported" for r in report["decisions"]
    )
    for line in FIXTURE.read_text().splitlines():
        row = json.loads(line)
        code, year, *_ = row["id"].split("-")
        assert (publish(sample(code, int(year)), row["text"]) != WITHHELD) == (
            row["gold"] == "supported"
        ), row["id"]


def test_live_usage_and_all_repaired_amounts():
    from evals.phase36 import verify_repairs
    from evals.v11.batch import CASES

    archive = Path(__file__).resolve().parents[1] / "docs/architecture/phase-3.6/live.json"
    rows = json.loads(archive.read_text())
    assert [r["run"] for r in rows] == [f"{code}-{year}" for code, year in CASES]
    for row in rows:
        usage = row["usage"]
        assert sorted(usage["provider"]) == sorted(usage["trace"])
        assert sum(a + b for a, b, _, _ in usage["trace"]) == usage["report_tokens"]
        verify_repairs(row["run"], row["repairs"])
    assert sum(r["usage"]["report_tokens"] for r in rows) == 245900
