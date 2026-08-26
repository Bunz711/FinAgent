"""
src/graph/tools.py 的 validate_financial_number_tool 单元测试。

验证修复后的归一化策略（与 fact_check.PCT_FIELDS 一致）：
- 比率类字段（roe 等）允许「小数/百分点」两种表示
- 非比率字段（营收、EPS 等）不做 ×100 缩放
"""
from __future__ import annotations

import pytest

from src.graph.tools import source_data_context, validate_financial_number_tool


class TestValidateFinancialNumberTool:
    def test_pct_field_accepts_both_forms(self):
        """ROE 源值 0.253：声称 25.3（百分点）或 0.253（小数）都应 valid"""
        with source_data_context({"core.roe": 0.253}):
            r1 = validate_financial_number_tool.invoke(
                {"claimed_value": 25.3, "field_path": "core.roe"})
            assert r1["valid"] is True

            r2 = validate_financial_number_tool.invoke(
                {"claimed_value": 0.253, "field_path": "core.roe"})
            assert r2["valid"] is True

    def test_pct_field_over_100_growth(self):
        """>100% 增速：源值 1.5，声称 150 → valid（回归：旧 abs<10 启发式会误判）"""
        with source_data_context({"core.revenue_yoy": 1.5}):
            r = validate_financial_number_tool.invoke(
                {"claimed_value": 150.0, "field_path": "core.revenue_yoy"})
            assert r["valid"] is True

    def test_non_pct_field_no_scaling(self):
        """营收 1505.6：声称 150560 不得因 ×100 缩放而通过"""
        with source_data_context({"core.revenue": 1505.6}):
            r = validate_financial_number_tool.invoke(
                {"claimed_value": 150560.0, "field_path": "core.revenue"})
            assert r["valid"] is False

    def test_non_pct_field_exact_match(self):
        """营收精确一致 → valid"""
        with source_data_context({"core.revenue": 1505.6}):
            r = validate_financial_number_tool.invoke(
                {"claimed_value": 1505.6, "field_path": "core.revenue"})
            assert r["valid"] is True

    def test_unknown_field_path_returns_error(self):
        with source_data_context({"core.revenue": 1505.6}):
            r = validate_financial_number_tool.invoke(
                {"claimed_value": 1.0, "field_path": "nonexistent.path"})
            assert "error" in r

    def test_suffix_match_resolves_path(self):
        """'revenue' 能通过后缀匹配到 extracted_data.core.revenue"""
        with source_data_context({"extracted_data.core.revenue": 1505.6}):
            r = validate_financial_number_tool.invoke(
                {"claimed_value": 1505.6, "field_path": "core.revenue"})
            assert r["valid"] is True
