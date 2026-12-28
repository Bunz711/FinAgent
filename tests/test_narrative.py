"""Exercise prose checks independently of the five structured metric slots."""
import json
from io import BytesIO

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from openpyxl import load_workbook

from evals.baseline import ScriptedModel, graph, run_store, snapshot
from evals.evidence import linked_sample
from src.application.history import outcome
from src.data_fetcher.period import restrict_period
from src.graph.narrative import WITHHELD, NarrativeReview, inspect_text
from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import DimensionAnalysis
from src.storage.dispatch import TaskQueue
from src.worker import consume
from tests import test_postgres as fixtures
from tests.test_dispatch import REQUEST
from tests.test_postgres import browser, sign_in

cluster, pg, members = fixtures.cluster, fixtures.pg, fixtures.members


@pytest.mark.parametrize("sentence", [
    "2022年营收为112.50亿元。", "营收同比增长12.5％，归母净利润同比增长10%。",
    "营业收入1,125,000万元", "毛利率45%，净利率10%，ROE为20%。", "资产负债率为35%。",
    "经营现金流为15亿。", "EPS 1元/股。", "市盈率25倍，流动比率2。", "经营稳定，利润承压。",
])
def test_supported_text_retained(sentence):
    review = NarrativeReview(snapshot("normal"))
    assert review.text("summary", sentence) == sentence
    assert review.audit["withheld"] == 0


@pytest.mark.parametrize("sentence", [
    "营收同比增长87%。", "归母净利润同比增长12.5%。", "营收同比下降12.5%。",
    "营收112.5万元。", "营收112.5亿美元。", "毛利率0.45%。", "净利率高于10%。",
    "净利率达10%，研发投入多达12亿元。", "2023年营业收入112.5亿元。", "存货周转率25倍。",
    "预计明年ROE为20%。", "营收同比增长百分之九百。", "毛利率提升45个百分点。", "EPS 1亿元。",
])
def test_unsafe_sentences_withheld(sentence):
    review = NarrativeReview(snapshot("normal"))
    assert review.text("summary", sentence) == WITHHELD
    assert review.audit["withheld"] == 1


def test_negative_zero_missing_and_inconsistent_history():
    wm = snapshot("normal")
    ed = wm.extracted_data
    ed.core.net_profit_yoy = -.1
    ed.core.roe = 0
    ed.core.eps = None
    assert inspect_text(wm, "净利润同比下降10%") == [("net_profit_yoy", "consistent")]
    assert inspect_text(wm, "ROE为0%") == [("roe", "consistent")]
    assert inspect_text(wm, "每股收益1元") == [("eps", "missing_source")]
    ed.history_revenue[0]["value"] = 99
    assert inspect_text(wm, "营收同比增长12.5%") == [("revenue_yoy", "conflicting_growth")]


def test_provenance_and_all_nested_fields():
    wm = linked_sample("000333", 2023)
    review = NarrativeReview(wm)
    assert review.text("summary", "营收同比增长8.18%") == "营收同比增长8.18%"
    assert review.audit["checks"][0]["source"] == "derived"
    wm.metadata.evidence["revenue"]["raw"] = "0"
    wm = restrict_period(wm, "2023")
    review = NarrativeReview(wm)
    assert review.text("summary", "营收3720.3728亿元") == WITHHELD
    bad = "净利润增加61%。"
    wm.dimension_results["growth"] = DimensionAnalysis(
        summary="保持关注。"+bad, key_findings=[bad], risk_flags=[bad], raw_response=bad,
        key_metrics=[dict(field="revenue", assessment=bad)])
    review.dimensions()
    assert wm.dimension_results["growth"].summary == "保持关注。"
    draft = dict(one_line_summary=bad, core_insight=bad, key_strengths=[bad], key_weaknesses=[bad],
                 ranked_risks=[dict(risk=bad)], fact_check_note=bad, extra=bad, overall_sentiment="positive")
    result = review.synthesis(draft)
    assert result["overall_sentiment"] == "neutral" and "原摘要已隐藏" in result["one_line_summary"]
    assert "61%" not in json.dumps([result, wm.to_dict()], ensure_ascii=False)
    assert review.audit["withheld"] == 10


class Corrupt(ScriptedModel):
    def invoke(self, messages):
        if self.synthesis:
            assert "867%" not in messages[1].content
            return AIMessage(content=json.dumps({"one_line_summary": "营收同比增长813%", "extra": "813%"}))
        msg = super().invoke(messages)
        data = json.loads(msg.content)
        data["key_findings"] = ["净利率867%"]
        return AIMessage(content=json.dumps(data))

    def stream(self, messages):
        content = self.invoke(messages).content
        yield AIMessageChunk(content=content[:10])
        yield AIMessageChunk(content=content[10:])


def models(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(graph, "create_llm_a", lambda cfg: Corrupt("normal"))
    monkeypatch.setattr(graph, "create_llm_b", lambda cfg: Corrupt("normal", True))
    monkeypatch.setattr(run_store, "_DB_PATH", tmp_path/"db")


def test_streaming_and_local_history(monkeypatch, tmp_path):
    models(monkeypatch, tmp_path)
    events = []
    wm = graph.run_analysis_on_wm(snapshot("normal"), AnalysisConfig(streaming_enabled=True,
                                                                    stream_callback=events.append))
    stored = run_store.get_run(wm.metadata.run_id)
    assert stored["status"] == outcome(wm, False) == "partial"
    assert wm.metadata.narrative_audit["withheld"] == 6
    assert wm.metadata.missing_usage == 6 and wm.fact_check.verified_count == 5
    assert any(e.event_type == "stage_end" for e in events)
    for text in (str(events), str(stored), str(wm.to_dict())):
        assert "813%" not in text and "867%" not in text


def test_worker_and_all_exports(pg, members, monkeypatch, tmp_path):
    models(monkeypatch, tmp_path)
    pw, (alice, _) = members
    monkeypatch.setenv("LLM_B_API_KEY", "offline")
    monkeypatch.setattr(graph, "fetch_all", lambda *a, **kw: snapshot("normal"))
    q = TaskQueue(pg)
    task = q.submit(alice.id, "review", REQUEST)
    assert consume(q, q.claim("worker"))
    assert q.read(alice.id, task)["status"] == "partial"
    path = f"/api/v1/tasks/{task}/export/"
    with browser() as client:
        sign_in(client, alice.username, pw)
        data = client.get(path+"json").json()
        assert data["metadata"]["narrative_audit"]["summary_replaced"]
        report = client.get(path+"markdown").text
        assert "原摘要已隐藏" in report
        wb = load_workbook(BytesIO(client.get(path+"excel").content))
        values = str([row for sheet in wb for row in sheet.values])
        assert "正文规则检查" in values
        for text in (str(data), report, values):
            assert "813%" not in text and "867%" not in text
