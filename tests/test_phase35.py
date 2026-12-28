import hashlib
import json
from collections import Counter

import pytest

from evals.phase35.claims import FIXTURE, build
from evals.phase35.diagnostic import ARCHIVE, diagnostic
from evals.phase35.experiment import Judge, run, sample
from src.graph.claim_review import resolve
from src.graph.narrative import WITHHELD, inspect_text, staged_review
from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import DimensionAnalysis


def test_frozen_claims():
    assert (
        hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
        == "1bf5382123d60cd8f1bf473182925cfe862f69d1c1c2351da8e005049eb9a54a"
    )
    rows = build()
    assert rows == [json.loads(s) for s in FIXTURE.read_text().splitlines()]
    assert len({r["id"] for r in rows}) == 328
    assert Counter(r["gold"] for r in rows) == {
        "supported": 119,
        "contradicted": 119,
        "insufficient": 90,
    }
    dev, test = ({r["id"][:6] for r in rows if r["split"] == k} for k in ("dev", "test"))
    assert dev.isdisjoint(test)


def test_paired_replay(tmp_path, monkeypatch):
    monkeypatch.delenv("FINAGENT_CLAIM_REVIEW", raising=False)
    inputs = [json.loads(s) for s in (ARCHIVE / "inputs.jsonl").read_text().splitlines()]
    snapshot = json.dumps(inputs)
    it = iter(json.loads(s) for s in (ARCHIVE / "answers.jsonl").read_text().splitlines())
    stats = run(inputs, Judge(it), tmp_path)
    assert next(it, None) is None
    assert json.dumps(inputs) == snapshot
    assert (tmp_path / "decisions.jsonl").read_bytes() == (ARCHIVE / "decisions.jsonl").read_bytes()
    original = json.loads((ARCHIVE / "scores.json").read_text())
    for result in (stats, original):
        for arm in result["reports"].values():
            arm.pop("review_ms")
    assert stats == original
    inputs[0]["accounting"]["trace"][0][0] += 1
    with pytest.raises(ValueError, match="Trace drift"):
        run(inputs, Judge(iter([])), tmp_path)
    assert stats["scores"]["test"]["local_alias"]["unsafe"] == 0
    assert list(diagnostic()) == [
        json.loads(s) for s in (ARCHIVE / "diagnostic.jsonl").read_text().splitlines()
    ]


@pytest.mark.parametrize(
    "text,status",
    [
        ("2022年营收为1241.00亿元", "consistent"),
        ("2022-2024年营收CAGR为17.35%", "consistent"),
        ("2022-2024年营收CAGR为17.36%", "mismatch"),
        ("2022-2024年营收累计增长17.35%", "mismatch"),
        ("2022-2024年营收累计下降-17.35%", "ambiguous_sign"),
        ("2024-2022年营收CAGR为17.35%", "missing_source"),
        ("2023-2025年营收CAGR为17.35%", "missing_source"),
        ("净现比为107.23%", "consistent"),
        ("净现比为1.07%", "mismatch"),
        ("净现比为1.07倍，研发支出1亿元", "unsupported_relation"),
        ("经营现金流对归母净利润的覆盖率为107.23%", "consistent"),
        ("预计净现比为1.07倍", "unsupported_context"),
        ("子公司净现比为1.07倍", "unsupported_context"),
        ("营收1708.99亿元，同比增长15.71%", "consistent"),
        ("营收1708.99亿元，同比下降15.71%", "mismatch"),
        ("营收1708.99亿元，其他业务，同比增长15.71%", "ambiguous_metric"),
    ],
)
def test_derived(text, status):
    assert inspect_text(sample("600519", 2024), text)[-1][1] == status


def test_small_growth_and_conflicting_sources():
    wm = sample("000651", 2024)
    assert inspect_text(wm, "2022—2024年营收CAGR为0.05%")[0][1] == "consistent"
    assert inspect_text(wm, "2022—2024年营收CAGR为0.06%")[0][1] == "mismatch"
    wm.extracted_data.history_revenue[0]["value"] = 0
    assert inspect_text(wm, "2022—2024年营收CAGR为0.05%")[0][1] == "missing_source"
    wm.extracted_data.core.net_profit = 0
    assert inspect_text(wm, "净现比为1倍")[0][1] == "missing_source"
    wm = sample("600519", 2024)
    wm.metadata.evidence_audit["rejected"] = ["operating_cash_flow"]
    assert inspect_text(wm, "净现比为1.07倍")[0][1] == "missing_source"


@pytest.mark.parametrize(
    "answer",
    [
        "{}",
        "invalid",
        '{"labels":["profit"]}',
        '{"labels":["cash","cash"]}',
        '{"labels":[true]}',
        TimeoutError("private"),
    ],
)
def test_failure_closed(answer):
    wm = sample("600519", 2024)
    wm.dimension_results["growth"] = DimensionAnalysis(
        summary="经营活动现金流净额为924.64亿元。营收1708.99亿元。"
    )

    def invoke(texts):
        if isinstance(answer, Exception):
            raise answer
        return answer

    review = staged_review(wm, None, invoke=invoke)
    review.dimensions()
    assert wm.dimension_results["growth"].summary == "营收1708.99亿元。"
    assert review.audit["withheld"] == 1
    assert "private" not in str(review.audit)


def test_local_and_hybrid_guard(monkeypatch):
    wm = sample("600519", 2024)
    draft = {
        "one_line_summary": "经营活动现金流净额为924.64亿元。",
        "key_strengths": ["经营活动现金流净额为1亿元。"],
    }
    monkeypatch.delenv("FINAGENT_CLAIM_REVIEW", raising=False)
    review = staged_review(wm, AnalysisConfig(), draft)
    assert review.synthesis(draft)["one_line_summary"] == draft["one_line_summary"]
    assert review.audit["classification"][0]["mode"] == "local_alias"
    assert review.audit["withheld"] == 1
    monkeypatch.setenv("FINAGENT_CLAIM_REVIEW", "hybrid")
    monkeypatch.setattr(
        "src.graph.claim_review.classify", lambda cfg, texts: '{"labels":["cash","cash"]}'
    )
    assert not staged_review(wm, AnalysisConfig(), draft).synthesis(draft)["key_strengths"]
    assert (
        staged_review(wm, AnalysisConfig(), draft).text(
            "x", "一季度经营活动现金流净额为924.64亿元。"
        )
        == WITHHELD
    )
    approved, _ = resolve(
        {str(i): "cash" for i in range(25)}, lambda ts: json.dumps({"labels": ["cash"] * len(ts)})
    )
    assert len(approved) == 24
