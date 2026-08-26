"""
src/tools/calculator.py 单元测试 — 五个财务计算工具 + 行业基准缓存

所有被测函数均为纯函数，不依赖网络或 LLM。测试不调用 akshare。
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

import src.tools.calculator as calc_mod


# ---- 全局 Fixture ----

@pytest.fixture(autouse=True)
def _isolated_benchmark_cache(monkeypatch):
    """
    将 industry_benchmarks.json 重定向到临时文件，隔离各测试用例。
    避免污染真实缓存，同时重置模块级缓存变量。
    """
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".json")
    tmp_path = Path(tmp.name)
    tmp.close()
    monkeypatch.setattr(calc_mod, "_BENCHMARK_FILE", tmp_path)
    monkeypatch.setattr(calc_mod, "_BENCHMARK_CACHE", None)  # 重置缓存
    yield tmp_path
    if tmp_path.exists():
        tmp_path.unlink()


# ============================================================
# Tool 1: calculate_growth — 增长率计算
# ============================================================

class TestCalculateGrowth:
    """增长率计算，包括单期和多期 CAGR"""

    def test_positive_growth(self):
        """正向增长：1505.6 从 1302.36 增长，YoY ≈ 15.6%"""
        result = calc_mod.calculate_growth(1505.60, 1302.36)
        assert result["current"] == 1505.6
        assert result["previous"] == 1302.36
        assert result["absolute_change"] == pytest.approx(203.24, abs=0.01)
        assert result["growth_rate"] == pytest.approx(0.15607, abs=0.001)
        assert "15.6%" in result["growth_rate_pct"]
        assert result["periods"] == 1
        assert result["cagr"] == pytest.approx(0.15607, abs=0.001)

    def test_negative_growth(self):
        """负增长：100 降到 80，growth_rate = -20%"""
        result = calc_mod.calculate_growth(80, 100)
        assert result["absolute_change"] == -20.0
        assert result["growth_rate"] == pytest.approx(-0.2)
        assert "-20.0%" in result["growth_rate_pct"]

    def test_zero_previous_value(self):
        """除数为零时应返回 error 信息，不抛异常"""
        result = calc_mod.calculate_growth(100, 0)
        assert result["growth_rate"] is None
        assert result["cagr"] is None
        assert "基数为0" in result["growth_rate_pct"]
        assert "error" in result

    def test_cagr_multi_period(self):
        """多年期 CAGR：3 年从 1000 到 1331 → CAGR = 10%"""
        result = calc_mod.calculate_growth(1331, 1000, periods=3)
        assert result["cagr"] == pytest.approx(0.1, abs=0.001)
        assert "10.0%" in result["cagr_pct"]

    def test_cagr_unavailable_for_negative_start(self):
        """起始值为负时 CAGR 无法计算，返回 None"""
        result = calc_mod.calculate_growth(100, -50, periods=2)
        assert result["cagr"] is None


# ============================================================
# Tool 2: get_industry_benchmark — 行业基准查询
# ============================================================

class TestGetIndustryBenchmark:
    """三级数据源策略：peer_median > json_config > not_found"""

    def test_tier1_dynamic_values(self):
        """优先使用动态计算的 peer 中位数"""
        result = calc_mod.get_industry_benchmark(
            "白酒", "roe", dynamic_values={"roe": 0.25, "gross_margin": 0.70}
        )
        assert result["value"] == 0.25
        assert result["source"] == "peer_median"
        assert result["display_value"] == "25.0%"

    def test_tier2_and_tier3_fallback_when_dynamic_missing(self):
        """动态值中缺失该指标时，依次回退 JSON config → not_found"""
        result = calc_mod.get_industry_benchmark(
            "白酒", "net_margin", dynamic_values={"roe": 0.25}
        )
        # "白酒" 不在临时缓存中 → 回退到 Tier 3 error 响应
        if "source" in result:
            assert result["source"] != "peer_median"
        else:
            assert "error" in result

    def test_tier3_not_found_returns_error(self):
        """完全未找到时返回 error + 可选行业列表"""
        result = calc_mod.get_industry_benchmark("不存在行业", "roe")
        assert "error" in result
        assert "available_industries" in result

    def test_ratio_metrics_display_as_percentage(self):
        """毛利率等比率类指标用百分比显示"""
        result = calc_mod.get_industry_benchmark(
            "测试", "gross_margin", dynamic_values={"gross_margin": 0.35}
        )
        assert result["display_value"] == "35.0%"

    def test_non_ratio_metrics_display_as_decimal(self):
        """营收等非比率指标用小数显示"""
        result = calc_mod.get_industry_benchmark(
            "测试", "revenue", dynamic_values={"revenue": 150.5}
        )
        assert result["display_value"] == "150.50"


# ============================================================
# Tool 3: validate_financial_number — 财务数据校验
# ============================================================

class TestValidateFinancialNumber:
    """比较 LLM 声称值 vs 真实源数据，判断幻觉"""

    def test_exact_match(self):
        """完全一致"""
        result = calc_mod.validate_financial_number(100.0, 100.0)
        assert result["valid"] is True
        assert result["absolute_diff"] == 0.0
        assert result["relative_diff"] == 0.0

    def test_within_default_tolerance(self):
        """误差 0.5% 在默认 1% 容差内 → valid"""
        result = calc_mod.validate_financial_number(100.5, 100.0)
        assert result["valid"] is True
        assert result["relative_diff"] == pytest.approx(0.005)

    def test_exceeds_default_tolerance(self):
        """误差 2% 超出默认 1% 容差 → invalid"""
        result = calc_mod.validate_financial_number(102.0, 100.0, tolerance=0.01)
        assert result["valid"] is False
        assert result["relative_diff"] == pytest.approx(0.02)

    def test_custom_tolerance_allows_wider_range(self):
        """放宽到 10% 时 5% 误差可通过"""
        result = calc_mod.validate_financial_number(105.0, 100.0, tolerance=0.10)
        assert result["valid"] is True

    def test_both_zero_is_valid(self):
        """双方均为零 → valid（无法计算相对差但不视为异常）"""
        result = calc_mod.validate_financial_number(0, 0)
        assert result["valid"] is True
        assert result["relative_diff"] == 0.0

    def test_source_zero_claimed_nonzero(self):
        """源值为零但声称值非零 → invalid"""
        result = calc_mod.validate_financial_number(50, 0)
        assert result["valid"] is False
        assert result["relative_diff"] is None
        assert "error" in result


# ============================================================
# Tool 4: get_historical_comparison — 历史趋势分析
# ============================================================

class TestGetHistoricalComparison:
    """历史数据的趋势判断、波动率、YoY 计算"""

    @pytest.fixture
    def upward_history(self):
        """逐年上升的 4 年期数据"""
        return [
            {"year": "2021", "value": 100.0},
            {"year": "2022", "value": 120.0},
            {"year": "2023", "value": 140.0},
            {"year": "2024", "value": 160.0},
        ]

    @pytest.fixture
    def downward_history(self):
        """逐年下降的 4 年期数据"""
        return [
            {"year": "2021", "value": 160.0},
            {"year": "2022", "value": 140.0},
            {"year": "2023", "value": 120.0},
            {"year": "2024", "value": 100.0},
        ]

    def test_upward_trend(self, upward_history):
        """逐年上升 → trend = 'up'"""
        result = calc_mod.get_historical_comparison(upward_history, metric_name="revenue")
        assert result["trend"] == "up"
        assert result["data_count"] == 4
        assert result["min_value"] == 100.0
        assert result["max_value"] == 160.0
        assert result["overall_growth_rate"] == pytest.approx(0.6)

    def test_downward_trend(self, downward_history):
        """逐年下降 → trend = 'down'"""
        result = calc_mod.get_historical_comparison(downward_history, metric_name="revenue")
        assert result["trend"] == "down"
        assert result["first_value"] == 160.0
        assert result["last_value"] == 100.0

    def test_insufficient_data_single_point(self):
        """仅 1 个数据点 → 返回 error"""
        result = calc_mod.get_historical_comparison(
            [{"year": "2024", "value": 100.0}], metric_name="test"
        )
        assert "error" in result

    def test_insufficient_data_empty(self):
        """空数据 → 返回 error"""
        result = calc_mod.get_historical_comparison([], metric_name="test")
        assert "error" in result

    def test_none_values_filtered_from_calculation(self):
        """
        含 None 值的历史数据：None 从 values 过滤，
        但 data_count 按原始 history_data 长度计数。
        """
        result = calc_mod.get_historical_comparison(
            [
                {"year": "2021", "value": 100.0},
                {"year": "2022", "value": None},
                {"year": "2023", "value": 140.0},
            ],
            metric_name="test",
        )
        # values 列表只含 [100.0, 140.0]，但 data_count = len(history_data) = 3
        assert result["data_count"] == 3

    def test_latest_yoy_change(self, upward_history):
        """最新一期 YoY：(160-140)/140 ≈ 14.3%"""
        result = calc_mod.get_historical_comparison(upward_history, metric_name="revenue")
        assert result["latest_change"] == pytest.approx(0.142857, abs=0.01)


# ============================================================
# Tool 5: get_peer_comparison — 同行对比
# ============================================================

class TestGetPeerComparison:
    """目标公司与同行的指标排名与百分位"""

    @pytest.fixture
    def peers(self):
        """模拟 3 家同行公司"""
        return [
            {"code": "000858", "name": "五粮液", "revenue": 832.0, "net_profit": 302.0,
             "roe": 0.25, "gross_margin": 0.75},
            {"code": "000568", "name": "泸州老窖", "revenue": 302.0, "net_profit": 132.0,
             "roe": 0.30, "gross_margin": 0.82},
            {"code": "002304", "name": "洋河股份", "revenue": 332.0, "net_profit": 100.0,
             "roe": 0.20, "gross_margin": 0.72},
        ]

    def test_ranking_middle_of_pack(self, peers):
        """茅台 ROE=0.28 排第 2/4"""
        result = calc_mod.get_peer_comparison(
            target_code="600519", target_name="贵州茅台",
            target_value=0.28, peers=peers, metric="roe",
        )
        # ROE 排序: 泸州老窖(0.30) > 茅台(0.28) > 五粮液(0.25) > 洋河(0.20)
        assert result["target_rank"] == "2/4"
        assert result["is_top"] is False
        assert result["is_bottom"] is False

    def test_top_rank(self, peers):
        """泸州老窖 ROE=0.30 排第 1/4"""
        result = calc_mod.get_peer_comparison(
            target_code="000568", target_name="泸州老窖",
            target_value=0.30, peers=peers, metric="roe",
        )
        assert result["is_top"] is True
        assert result["target_rank"] == "1/4"

    def test_target_value_none_returns_error(self, peers):
        """目标公司该指标缺失时返回 error"""
        result = calc_mod.get_peer_comparison(
            target_code="600519", target_name="贵州茅台",
            target_value=None, peers=peers, metric="roe",
        )
        assert "error" in result

    def test_no_peers_self_only(self):
        """无同行数据时 rank = 1/1"""
        result = calc_mod.get_peer_comparison(
            target_code="600519", target_name="贵州茅台",
            target_value=0.28, peers=[], metric="roe",
        )
        assert result["target_rank"] == "1/1"
        assert result["target_percentile"] == 1.0

    def test_float_inexact_target_no_crash(self):
        """浮点不精确相等的 target（0.30000000000000004）不应抛 ValueError（修复 index()）"""
        peers = [
            {"code": "A", "roe": 0.2},
            {"code": "B", "roe": 0.3},
        ]
        result = calc_mod.get_peer_comparison(
            target_code="600519", target_name="贵州茅台",
            target_value=0.30000000000000004, peers=peers, metric="roe",
        )
        assert "error" not in result
        assert result["target_rank"].startswith("1/")


# ============================================================
# compute_industry_median_from_peers — 行业中位数计算
# ============================================================

class TestComputeIndustryMedian:
    """从 peer 财务数据动态计算行业中位数"""

    def test_median_odd_count(self):
        """奇数个值 → 取中间值"""
        peers = [
            {"code": "A", "roe": 0.20},
            {"code": "B", "roe": 0.30},
            {"code": "C", "roe": 0.25},
        ]
        result = calc_mod.compute_industry_median_from_peers(peers)
        assert result["roe"] == 0.25

    def test_median_even_count(self):
        """偶数个值 → 取中间两个的平均"""
        peers = [
            {"code": "A", "roe": 0.20},
            {"code": "B", "roe": 0.30},
            {"code": "C", "roe": 0.25},
            {"code": "D", "roe": 0.35},
        ]
        result = calc_mod.compute_industry_median_from_peers(peers)
        assert result["roe"] == 0.275

    def test_single_peer_insufficient(self):
        """仅 1 个 peer → 返回空 dict"""
        peers = [{"code": "A", "roe": 0.20}]
        result = calc_mod.compute_industry_median_from_peers(peers)
        assert result == {}

    def test_empty_peers_returns_empty(self):
        """空列表 → 返回空 dict"""
        result = calc_mod.compute_industry_median_from_peers([])
        assert result == {}

    def test_none_values_excluded_from_median(self):
        """None 值不计入中位数计算"""
        peers = [
            {"code": "A", "roe": 0.20},
            {"code": "B", "roe": None},
            {"code": "C", "roe": 0.30},
        ]
        result = calc_mod.compute_industry_median_from_peers(peers)
        # 有效值: 0.20, 0.30 → 中位数 (0.20+0.30)/2 = 0.25
        assert result["roe"] == 0.25

    def test_net_margin_derived_from_revenue_and_profit(self):
        """net_margin 由 revenue 中位数和 net_profit 中位数推算"""
        peers = [
            {"code": "A", "revenue": 100, "net_profit": 20},
            {"code": "B", "revenue": 200, "net_profit": 30},
            {"code": "C", "revenue": 300, "net_profit": 50},
        ]
        result = calc_mod.compute_industry_median_from_peers(peers)
        # revenue 中位数: 200, net_profit 中位数: 30 → net_margin = 30/200 = 0.15
        assert "net_margin" in result
        assert result["net_margin"] == 0.15

    def test_debt_ratio_included_in_median(self):
        """debt_ratio 计入行业中位数（修复：财务健康维度行业基准恒为 N/A）"""
        peers = [
            {"code": "A", "debt_ratio": 0.20},
            {"code": "B", "debt_ratio": 0.30},
            {"code": "C", "debt_ratio": 0.25},
        ]
        result = calc_mod.compute_industry_median_from_peers(peers)
        assert result["debt_ratio"] == 0.25


# ============================================================
# update_benchmark_config + load_benchmark_cache_info — 缓存读写
# ============================================================

class TestBenchmarkCache:
    """行业基准 JSON 缓存的读写（Agent Memory 机制）"""

    def test_update_and_load_roundtrip(self, _isolated_benchmark_cache):
        """写入后能正确读取，含 _metric_count 统计"""
        calc_mod.update_benchmark_config("白酒", {"roe": 0.25, "gross_margin": 0.70})
        info = calc_mod.load_benchmark_cache_info()
        assert "白酒" in info
        assert info["白酒"]["roe"] == 0.25
        assert info["白酒"]["gross_margin"] == 0.70
        assert info["白酒"]["_metric_count"] == 2

    def test_update_merges_into_existing(self, _isolated_benchmark_cache):
        """多次 update 同一行业 → 合并，不覆盖已有指标"""
        calc_mod.update_benchmark_config("白酒", {"roe": 0.25})
        calc_mod.update_benchmark_config("白酒", {"gross_margin": 0.70})
        info = calc_mod.load_benchmark_cache_info()
        assert info["白酒"]["roe"] == 0.25
        assert info["白酒"]["gross_margin"] == 0.70
        assert info["白酒"]["_metric_count"] == 2

    def test_new_cache_is_empty(self, _isolated_benchmark_cache):
        """全新缓存（无文件时）→ 返回空 dict"""
        info = calc_mod.load_benchmark_cache_info()
        assert info == {}
