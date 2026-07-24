"""
src/data_fetcher/adapter.py 单元测试 — 数据适配与 LLM prompt 构建

验证 build_data_context 在各种数据缺失场景下的输出正确性。
不依赖 akshare 或 LLM。
"""
from __future__ import annotations

from src.data_fetcher.adapter import build_data_context
from src.models.working_memory import (
    CoreFinancials,
    ExtractedData,
    FinancialStatement,
    KeyRatios,
    WorkingMemory,
)


# ============================================================
# build_data_context — WorkingMemory → LLM 可读文本
# ============================================================

class TestBuildDataContext:
    """将 WorkingMemory 转为结构化文本 prompt"""

    # ── 最小数据场景 ──

    def test_minimal_data_does_not_crash(self):
        """只有公司名和代码，所有财务值为 None → 不抛异常"""
        wm = WorkingMemory()
        wm.extracted_data = ExtractedData(
            company_name="测试公司",
            stock_code="000001",
            fiscal_year="2024",
            industry_name="测试行业",
        )
        wm.extracted_data.core = CoreFinancials()  # 全 None

        result = build_data_context(wm)
        assert "测试公司" in result
        assert "000001" in result
        assert "2024" in result
        assert "测试行业" in result
        # 所有值为 None 时应显示 N/A
        assert "N/A" in result

    # ── 完整数据场景 ──

    def test_full_data_includes_all_sections(self):
        """完整数据应包含：公司信息 + 12 核心字段 + 三张报表 + 比率 + 同行 + 字段路径"""
        core = CoreFinancials(
            revenue=1500.0, revenue_yoy=0.156, net_profit=300.0,
            net_profit_yoy=0.20, gross_margin=0.75, net_margin=0.20,
            roe=0.30, debt_ratio=0.35, operating_cash_flow=250.0,
            eps=12.5, current_ratio=2.5, pe_ratio=25.0,
        )
        ks = FinancialStatement(
            year="2024", revenue=1500.0, operating_cost=375.0,
            selling_expense=30.0, admin_expense=50.0, rd_expense=10.0,
            operating_profit=1035.0, net_profit_parent=300.0,
        )
        bs = FinancialStatement(
            year="2024", total_assets=3000.0, total_liabilities=1050.0,
            equity_parent=1950.0, cash_equivalents=500.0,
            inventory=200.0, accounts_receivable=100.0,
        )
        cf = FinancialStatement(
            year="2024", operating_cash_flow=250.0, investing_cash_flow=-100.0,
            financing_cash_flow=-50.0, capex=80.0, free_cash_flow=170.0,
        )
        kr = KeyRatios(
            year="2024", gross_margin=0.75, net_margin=0.20, roe=0.30,
            roa=0.10, debt_ratio=0.35, current_ratio=2.5, quick_ratio=1.8,
            eps=12.5, bvps=65.0, asset_turnover=0.5, inventory_turnover=2.0,
            revenue_yoy=0.156, net_profit_yoy=0.20,
        )

        ed = ExtractedData(
            company_name="贵州茅台",
            stock_code="600519",
            fiscal_year="2024",
            core=core,
            income_statement=ks,
            balance_sheet=bs,
            cash_flow=cf,
            key_ratios=kr,
            industry_name="白酒",
            peers=[
                {"code": "000858", "name": "五粮液", "revenue": 832.0,
                 "net_profit": 302.0, "roe": 0.25, "gross_margin": 0.75},
            ],
            history_revenue=[
                {"year": "2021", "value": 1095.0},
                {"year": "2022", "value": 1241.0},
            ],
            history_net_profit=[
                {"year": "2021", "value": 260.0},
            ],
        )
        wm = WorkingMemory()
        wm.extracted_data = ed

        result = build_data_context(wm)

        # 公司信息 + 核心字段
        assert "贵州茅台" in result
        assert "600519" in result
        assert "1500.00" in result  # revenue
        assert "15.6%" in result   # revenue_yoy
        assert "30.0%" in result   # ROE
        assert "12.50元" in result  # EPS with unit

        # 各报表模块
        assert "利润表（详细）" in result
        assert "资产负债表（详细）" in result
        assert "现金流量表（详细）" in result
        assert "关键财务比率" in result
        assert "历史营收趋势" in result
        assert "历史净利趋势" in result

        # 同行
        assert "五粮液" in result
        assert "000858" in result

        # 字段路径参考（末尾）
        assert "source_field" in result
        assert "extracted_data.core.revenue" in result

    # ── 缺失模块场景 ──

    def test_no_detailed_statements_omits_sections(self):
        """无三张报表和比率时，对应模块标题不出现"""
        wm = WorkingMemory()
        wm.extracted_data = ExtractedData(
            company_name="测试", stock_code="000001", fiscal_year="2024",
            industry_name="行业",
        )
        wm.extracted_data.core = CoreFinancials(revenue=100.0, roe=0.15)

        result = build_data_context(wm)

        assert "测试" in result
        assert "利润表（详细）" not in result
        assert "资产负债表（详细）" not in result
        assert "现金流量表（详细）" not in result
        assert "关键财务比率" not in result

    def test_no_history_omits_trend_sections(self):
        """无历史数据时不出现历史趋势模块"""
        wm = WorkingMemory()
        wm.extracted_data = ExtractedData(
            company_name="测试", stock_code="000001", fiscal_year="2024",
            industry_name="行业",
        )
        wm.extracted_data.core = CoreFinancials()

        result = build_data_context(wm)
        assert "历史营收趋势" not in result
        assert "历史净利趋势" not in result
        assert "历史ROE趋势" not in result

    def test_no_peers_omits_peer_section(self):
        """无同行数据时不出现同行模块"""
        wm = WorkingMemory()
        wm.extracted_data = ExtractedData(
            company_name="测试", stock_code="000001", fiscal_year="2024",
            industry_name="行业",
        )
        wm.extracted_data.core = CoreFinancials()

        result = build_data_context(wm)
        assert "同行可比公司" not in result

    def test_peer_with_none_financials_displays_na(self):
        """同行财务数据为 None 时显示 N/A，不抛异常"""
        wm = WorkingMemory()
        wm.extracted_data = ExtractedData(
            company_name="测试", stock_code="000001", fiscal_year="2024",
            industry_name="行业",
            peers=[{"code": "000001", "name": "测试同行",
                    "revenue": None, "net_profit": None, "roe": None, "gross_margin": None}],
        )
        wm.extracted_data.core = CoreFinancials()

        result = build_data_context(wm)
        assert "测试同行" in result
        assert "N/A" in result
