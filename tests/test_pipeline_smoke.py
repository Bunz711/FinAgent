"""
FinAgent v4.0.1 pipeline smoke test.

Mocks all LLM calls to verify the 10-node pipeline compiles and runs
end-to-end without real network requests.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from langchain_core.messages import AIMessage

from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import (
    CoreFinancials,
    ExtractedData,
    FinancialStatement,
    KeyRatios,
    WorkingMemory,
)


# ── Mock LLM factory ────────────────────────────────────────────────────────

def _make_mock_llm(json_response: dict, model_name: str = "mock-model"):
    """Create a fake ChatOpenAI that returns a JSON AIMessage."""
    mock = MagicMock()
    mock.model_name = model_name

    def _bind_tools(tools):
        return mock
    mock.bind_tools = _bind_tools

    def _invoke(messages):
        content = json.dumps(json_response, ensure_ascii=False)
        return AIMessage(content=content, response_metadata={
            "token_usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
        })
    mock.invoke = _invoke

    def _stream(messages):
        content = json.dumps(json_response, ensure_ascii=False)
        yield AIMessage(content=content, response_metadata={
            "token_usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
        })
    mock.stream = _stream

    return mock


# ── Mock dimension analysis responses ───────────────────────────────────────

def _dim_response(dimension: str, sentiment: str = "positive") -> dict:
    """Standard dimension analysis JSON with structured key_metrics."""
    return {
        "dimension": dimension,
        "summary": f"{dimension} analysis summary",
        "key_metrics": [
            {"name": "营收增速", "field": "revenue_yoy", "value": 0.156, "unit": "%", "assessment": "高于行业"},
            {"name": "ROE", "field": "roe", "value": 0.253, "unit": "%", "assessment": "行业领先"},
        ],
        "key_findings": [
            f"{dimension} finding 1: revenue growth 15.6%",
            f"{dimension} finding 2: ROE 25.3%",
            f"{dimension} finding 3: debt ratio 35%",
        ],
        "risk_flags": [],
        "sentiment": sentiment,
        "confidence": 0.85,
    }


def _synthesis_response() -> dict:
    return {
        "overall_sentiment": "positive",
        "overall_confidence": 0.80,
        "one_line_summary": "公司财务健康，盈利能力优秀，成长性良好",
        "core_insight": "这是一家高质量的现金牛公司，盈利能力和财务健康度无可挑剔",
        "ranked_risks": [
            {"rank": 1, "risk": "营收增速放缓", "severity": "medium", "source_dimension": "growth"},
        ],
        "key_strengths": ["盈利能力优秀", "财务健康"],
        "key_weaknesses": ["增速放缓"],
        "fact_check_note": "事实核验通过率 100%",
    }


# ── Helpers ─────────────────────────────────────────────────────────────────

def _make_wm_with_data() -> WorkingMemory:
    """Create a WorkingMemory with minimal real-looking data."""
    wm = WorkingMemory()
    core = CoreFinancials(
        revenue=1505.60, revenue_yoy=0.156,
        net_profit=747.30, net_profit_yoy=0.128,
        gross_margin=0.75, net_margin=0.496,
        roe=0.253, debt_ratio=0.35,
        operating_cash_flow=665.0, eps=59.49,
        current_ratio=4.5, pe_ratio=28.5,
    )
    ed = ExtractedData(
        company_name="贵州茅台", stock_code="600519", fiscal_year="2024",
        core=core, industry_name="白酒",
        income_statement=FinancialStatement(year="2024", revenue=1505.60),
        balance_sheet=FinancialStatement(year="2024", total_assets=3000.0),
        cash_flow=FinancialStatement(year="2024", operating_cash_flow=665.0),
        key_ratios=KeyRatios(year="2024", roe=0.253, gross_margin=0.75),
        history_revenue=[
            {"year": "2021", "value": 1095.0}, {"year": "2022", "value": 1241.0},
            {"year": "2023", "value": 1302.36}, {"year": "2024", "value": 1505.60},
        ],
        history_net_profit=[
            {"year": "2021", "value": 524.0}, {"year": "2022", "value": 627.0},
            {"year": "2023", "value": 657.0}, {"year": "2024", "value": 747.30},
        ],
    )
    wm.extracted_data = ed
    wm.report_meta.company_name = "贵州茅台"
    wm.report_meta.stock_code = "600519"
    return wm


# ── Tests ───────────────────────────────────────────────────────────────────

class TestPipelineV4:
    """Mocked end-to-end pipeline tests for v4.0.1."""

    def test_graph_compiles(self):
        """The graph includes a research router before the legacy dimensions."""
        from src.graph.graph import _build_graph
        graph = _build_graph()
        node_names = {n for n in graph.nodes if n != "__start__"}
        expected = {
            "fetch", "data_quality", "research", "analyze_dimensions",
            "fact_check", "synthesis", "output",
        }
        assert node_names == expected
        assert len(node_names) == 7

    def test_data_quality_model(self):
        """DataQualityReport should correctly assess completeness."""
        from src.graph.data_quality import assess_data_quality
        wm = _make_wm_with_data()
        dq = assess_data_quality(wm)

        assert dq.core_fields_total == 16  # 12 core + 三张报表 + key_ratios
        assert dq.core_fields_fetched == 16
        assert dq.completeness_pct == 1.0
        assert dq.reliability == "high"
        assert dq.is_analysis_feasible() is True

    def test_data_quality_insufficient(self):
        """Empty data should trigger insufficient reliability."""
        from src.graph.data_quality import assess_data_quality
        wm = WorkingMemory()
        dq = assess_data_quality(wm)

        assert dq.completeness_pct == 0.0
        assert dq.reliability == "insufficient"
        assert dq.is_analysis_feasible() is False

    def test_fact_check(self):
        """FactCheck should verify structured key_metrics against source data."""
        from src.graph.fact_check import auto_fact_check
        from src.models.working_memory import DimensionAnalysis

        wm = _make_wm_with_data()
        wm.dimension_results["growth"] = DimensionAnalysis(
            dimension="growth",
            summary="营收增长15.6%",
            key_metrics=[
                {"name": "营收增速", "field": "revenue_yoy", "value": 0.156, "unit": "%"},
                {"name": "ROE", "field": "roe", "value": 0.253, "unit": "%"},
            ],
            key_findings=["营收增速15.6%", "ROE为25.3%"],
            sentiment="positive",
        )

        fc = auto_fact_check(wm)
        # Should have 2 claims from key_metrics
        assert fc.total_claims == 2
        assert fc.verified_count == 2  # Both should match source data
        assert fc.accuracy_pct == 1.0

    def test_fact_check_pct_over_100(self):
        """>100% 增速（源数据 1.5=150%，LLM 声称 150 百分点）应判 verified 而非 mismatch"""
        from src.graph.fact_check import auto_fact_check
        from src.models.working_memory import DimensionAnalysis

        wm = _make_wm_with_data()
        wm.extracted_data.core.revenue_yoy = 1.5  # 150% 增速（小数表示）
        wm.dimension_results["growth"] = DimensionAnalysis(
            dimension="growth",
            summary="",
            key_metrics=[
                {"name": "营收增速", "field": "revenue_yoy", "value": 150, "unit": "%"},
            ],
        )

        fc = auto_fact_check(wm)
        assert fc.total_claims == 1
        assert fc.verified_count == 1
        assert fc.mismatch_count == 0

    def test_fact_check_non_pct_field_not_scaled(self):
        """非比率字段（如营收 1505.6）声称 150560 不应通过（不得 ×100 缩放）"""
        from src.graph.fact_check import auto_fact_check
        from src.models.working_memory import DimensionAnalysis

        wm = _make_wm_with_data()
        wm.dimension_results["growth"] = DimensionAnalysis(
            dimension="growth",
            summary="",
            key_metrics=[
                {"name": "营收", "field": "revenue", "value": 150560.0},
            ],
        )

        fc = auto_fact_check(wm)
        assert fc.total_claims == 1
        assert fc.verified_count == 0
        assert fc.mismatch_count == 1

    def test_dimension_analysis_parsing(self):
        """run_dimension_analysis should parse JSON into DimensionAnalysis."""
        from src.graph.agents import run_dimension_analysis
        from src.models.analysis_context import AnalysisConfig

        config = AnalysisConfig(streaming_enabled=False)
        llm = _make_mock_llm(_dim_response("growth"))
        wm = _make_wm_with_data()

        # Need to mock create_llm_a
        with patch("src.graph.agents._make_agent_subgraph") as mock_subgraph:
            # Build a mock subgraph that returns our data
            subgraph_mock = MagicMock()
            def _invoke(state):
                content = json.dumps(_dim_response("growth"), ensure_ascii=False)
                msg = AIMessage(content=content, response_metadata={
                    "token_usage": {"total_tokens": 150}
                })
                return {"messages": [msg], "round_count": 0}
            subgraph_mock.invoke = _invoke
            mock_subgraph.return_value = subgraph_mock

            result = run_dimension_analysis(config, llm, "growth", wm)

        assert result.dimension == "growth"
        assert len(result.key_findings) == 3
        assert result.sentiment == "positive"
        assert result.confidence == 0.85

    def test_full_pipeline_runs(self, monkeypatch):
        """Full pipeline should run end-to-end with all LLMs mocked."""
        from src.graph.graph import analyze_with_langgraph
        from src.models.analysis_context import AnalysisConfig

        # Inject fake API keys so has_provider() passes
        monkeypatch.setenv("LLM_A_API_KEY", "sk-test-a")
        monkeypatch.setenv("LLM_B_API_KEY", "sk-test-b")

        config = AnalysisConfig(streaming_enabled=False)

        # Create mock LLMs that return valid dimension responses
        mock_llm_a = _make_mock_llm(_dim_response("growth"))
        mock_llm_b = _make_mock_llm(_synthesis_response())

        # Patch LLM factories and data fetcher
        with patch("src.graph.graph.create_llm_a", return_value=mock_llm_a), \
             patch("src.graph.graph.create_llm_b", return_value=mock_llm_b), \
             patch("src.graph.graph.fetch_all", return_value=_make_wm_with_data()), \
             patch("src.graph.agents._make_agent_subgraph") as mock_subgraph:

            def _invoke(state):
                # Return appropriate response based on messages
                msgs = state.get("messages", [])
                content = ""
                for m in msgs:
                    if hasattr(m, 'content') and '综合' in str(m.content):
                        content = json.dumps(_synthesis_response(), ensure_ascii=False)
                        break
                if not content:
                    content = json.dumps(_dim_response("growth"), ensure_ascii=False)

                msg = AIMessage(content=content, response_metadata={
                    "token_usage": {"total_tokens": 150}
                })
                return {"messages": [msg], "round_count": 0}

            subgraph_mock = MagicMock()
            subgraph_mock.invoke = _invoke
            mock_subgraph.return_value = subgraph_mock

            # Override graph's _build_graph to use mocked data
            wm = analyze_with_langgraph(config=config, stock_code="600519")

        # Verify pipeline completed
        assert wm is not None
        assert wm.stage == "OUTPUT"
        assert wm.data_quality is not None
        assert len(wm.dimension_results) >= 1
        assert wm.fact_check is not None

    def test_report_generates(self):
        """render_markdown_report should produce a markdown string."""
        from src.output.report_generator import render_markdown_report
        from src.models.working_memory import DimensionAnalysis, DataQualityReport, FactCheckReport

        wm = _make_wm_with_data()
        wm.data_quality = DataQualityReport(
            core_fields_total=12, core_fields_fetched=12,
            completeness_pct=1.0, reliability="high",
        )
        wm.dimension_results["growth"] = DimensionAnalysis(
            dimension="growth",
            summary="营收稳健增长",
            key_metrics=[
                {"name": "营收增速", "field": "revenue_yoy", "value": 0.156},
            ],
            key_findings=["营收增速15.6%", "净利增速12.8%", "持续正增长"],
            risk_flags=["增速略放缓"],
            sentiment="positive", confidence=0.85,
        )
        wm.dimension_results["profitability"] = DimensionAnalysis(
            dimension="profitability",
            summary="盈利能力优秀",
            key_metrics=[
                {"name": "毛利率", "field": "gross_margin", "value": 0.75},
            ],
            key_findings=["毛利率75%", "ROE 25.3%", "净利率49.6%"],
            sentiment="positive", confidence=0.90,
        )
        wm.dimension_results["_synthesis"] = {
            "overall_sentiment": "positive",
            "overall_confidence": 0.80,
            "one_line_summary": "财务健康，盈利优秀",
            "core_insight": "高质量现金牛公司",
            "ranked_risks": [],
            "key_strengths": ["盈利优秀"],
            "key_weaknesses": [],
            "fact_check_note": "通过率100%",
        }
        wm.fact_check = FactCheckReport(
            total_claims=3, verified_count=3,
            accuracy_pct=1.0,
        )

        report = render_markdown_report(wm)

        assert "贵州茅台" in report
        assert "五维度分析" in report
        assert "事实核验" in report
        assert "综合评估" in report
        assert "positive" in report

    def test_excel_generates(self, tmp_path):
        """generate_excel_report should create a valid .xlsx file."""
        from src.output.excel_exporter import generate_excel_report
        from src.models.working_memory import DimensionAnalysis, DataQualityReport, FactCheckReport

        wm = _make_wm_with_data()
        wm.dimension_results["growth"] = DimensionAnalysis(
            dimension="growth", summary="test",
            key_metrics=[{"name": "ROE", "field": "roe", "value": 0.253}],
            key_findings=["finding 1"], sentiment="positive",
        )
        wm.dimension_results["_synthesis"] = {"overall_sentiment": "positive"}
        wm.fact_check = FactCheckReport(total_claims=0)

        output = tmp_path / "test_report.xlsx"
        result = generate_excel_report(wm, str(output))

        assert result == str(output)
        assert output.exists()
        assert output.stat().st_size > 0

    def test_excel_formula_injection_sanitized(self):
        """Excel 单元格以 = + - @ 开头的内容被加前导单引号（CWE-1236）"""
        from src.output.excel_exporter import _sanitize_cell

        assert _sanitize_cell("=SUM(A1)") == "'=SUM(A1)"
        assert _sanitize_cell("+1+1") == "'+1+1"
        assert _sanitize_cell("@cmd") == "'@cmd"
        assert _sanitize_cell("-10%") == "'-10%"
        assert _sanitize_cell("正常文本") == "正常文本"
        assert _sanitize_cell(1505.6) == 1505.6
        assert _sanitize_cell(None) is None

    def test_report_generates_with_string_numbers(self):
        """core 字段/置信度为字符串数字时报告不崩溃（输出层健壮性）"""
        from src.output.report_generator import render_markdown_report
        from src.models.working_memory import DimensionAnalysis

        wm = _make_wm_with_data()
        wm.extracted_data.core.revenue = "1505.6"
        wm.extracted_data.core.roe = "0.253"
        wm.dimension_results["growth"] = DimensionAnalysis(
            dimension="growth", summary="test", key_findings=["f1"],
            confidence="0.85", sentiment="positive",
        )
        wm.dimension_results["_synthesis"] = {
            "overall_confidence": "0.80", "ranked_risks": [{"severity": "high", "risk": "x"}],
        }

        report = render_markdown_report(wm)
        # _fmt 带千分位逗号（1,505.60亿），两种形式都接受
        assert ("1505" in report) or ("1,505" in report)
        assert "成长性" in report  # 维度标题为中文标签


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
