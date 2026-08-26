"""
src/data_fetcher/akshare_fetcher.py 量纲归一化契约测试。

锁定核心量纲约定（v4.0.1 修复后）：
- 金额类字段（营收/净利/现金流）最终为「亿元」
- 比率类字段（毛利率/净利率/ROE/负债率/增速）最终为「小数 0-1」
- _safe_float 不做 % 除法（避免双重换算），归一化统一在 _get_col(is_pct=True)
- 报告期行选择严格按目标年 12-31，不静默回退累计期间

测试通过 mock akshare 接口，不发起真实网络请求。
"""
from __future__ import annotations

import pandas as pd
import pytest

from src.data_fetcher import akshare_fetcher as fetcher


# ============================================================
# _safe_float — 单位后缀与字符解析
# ============================================================

class TestSafeFloat:
    def test_yi_suffix(self):
        """'1505.60亿' → 1.5056e11（元）"""
        assert fetcher._safe_float("1505.60亿") == pytest.approx(1.5056e11)

    def test_wan_suffix(self):
        """'123.45万' → 1.2345e6"""
        assert fetcher._safe_float("123.45万") == pytest.approx(1.2345e6)

    def test_comma_thousands(self):
        """千分位逗号：'1,505.60亿' 可解析"""
        assert fetcher._safe_float("1,505.60亿") == pytest.approx(1.5056e11)

    def test_pct_suffix_keeps_raw_number(self):
        """'91.8%' → 91.8（不做除法，归一化由 _get_col 负责）"""
        assert fetcher._safe_float("91.8%") == pytest.approx(91.8)
        assert fetcher._safe_float("150%") == pytest.approx(150.0)

    def test_plain_number(self):
        assert fetcher._safe_float(1505.6) == 1505.6
        assert fetcher._safe_float("0.918") == pytest.approx(0.918)

    def test_invalid_values(self):
        """NaN / None / 空串 / 乱码 → None"""
        assert fetcher._safe_float(None) is None
        assert fetcher._safe_float("nan") is None
        assert fetcher._safe_float("") is None
        assert fetcher._safe_float("N/A") is None
        assert fetcher._safe_float("abc") is None


# ============================================================
# _get_col — is_pct 归一化
# ============================================================

class TestGetCol:
    def test_pct_points_to_decimal(self):
        """百分点 91.8（数值）→ 小数 0.918"""
        assert fetcher._get_col({"销售毛利率": 91.8}, "销售毛利率", is_pct=True) == pytest.approx(0.918)

    def test_pct_string_to_decimal(self):
        """'91.8%' 字符串 → 0.918（不再双重换算）"""
        assert fetcher._get_col({"销售毛利率": "91.8%"}, "销售毛利率", is_pct=True) == pytest.approx(0.918)

    def test_pct_over_100_not_double_converted(self):
        """>100% 增速：'150%' → 1.5（关键回归：旧代码会错误压到 0.015）"""
        assert fetcher._get_col({"营收增速": "150%"}, "营收增速", is_pct=True) == pytest.approx(1.5)

    def test_decimal_stays_decimal(self):
        """已是小数 0.918 → 不变"""
        assert fetcher._get_col({"销售毛利率": 0.918}, "销售毛利率", is_pct=True) == pytest.approx(0.918)

    def test_money_field_no_pct(self):
        """金额字段：'1505.60亿' → 元数值，不做 % 归一化"""
        assert fetcher._get_col({"营业总收入": "1505.60亿"}, "营业总收入") == pytest.approx(1.5056e11)

    def test_missing_returns_none(self):
        assert fetcher._get_col({"其他": 1}, "不存在列") is None


# ============================================================
# _to_em_symbol — 代码前缀路由
# ============================================================

class TestToEmSymbol:
    def test_sh_stock(self):
        assert fetcher._to_em_symbol("600519") == "SH600519"

    def test_sz_stock(self):
        assert fetcher._to_em_symbol("000858") == "SZ000858"
        assert fetcher._to_em_symbol("300750") == "SZ300750"

    def test_bj_stock(self):
        """北交所 4/8 开头 → BJ 前缀（修复：旧代码误路由为 SZ）"""
        assert fetcher._to_em_symbol("430047") == "BJ430047"
        assert fetcher._to_em_symbol("830799") == "BJ830799"

    def test_already_prefixed(self):
        assert fetcher._to_em_symbol("SH600519") == "SH600519"


# ============================================================
# _fetch_core_fields — 端到端量纲契约（mock akshare）
# ============================================================

def _make_ths_df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


class TestFetchCoreFields:
    def test_normalizes_all_units(self, monkeypatch):
        """核心 12 字段：金额→亿元、比率→小数、yoy→小数"""
        df = _make_ths_df([
            {"报告日期": "2023-12-31", "营业总收入": "1275.00亿", "净资产收益率": 34.9},
            {"报告日期": "2024-12-31", "营业总收入": "1505.60亿", "归属母公司净利润": "747.30亿",
             "净资产收益率": 32.2, "每股收益": 59.49, "销售毛利率": 91.8,
             "销售净利率": 49.6, "资产负债率": 35.0,
             "营业总收入同比增长率": 15.6, "净利润同比增长率": 12.8},
        ])
        monkeypatch.setattr(fetcher.ak, "stock_financial_abstract_ths",
                            lambda symbol, indicator: df)
        monkeypatch.setattr(fetcher.ak, "stock_financial_analysis_indicator",
                            lambda symbol, start_year: pd.DataFrame())

        core = fetcher._fetch_core_fields("600519", "2024")

        assert core.revenue == pytest.approx(1505.6)          # 亿元
        assert core.net_profit == pytest.approx(747.3)        # 亿元
        assert core.roe == pytest.approx(0.322)               # 小数
        assert core.gross_margin == pytest.approx(0.918)      # 小数
        assert core.net_margin == pytest.approx(0.496)        # 小数
        assert core.debt_ratio == pytest.approx(0.35)         # 小数
        assert core.revenue_yoy == pytest.approx(0.156)       # 小数
        assert core.net_profit_yoy == pytest.approx(0.128)    # 小数
        assert core.eps == pytest.approx(59.49)

    def test_roe_negative_not_misnormalized(self, monkeypatch):
        """负 ROE（-5.0 百分点）→ -0.05 小数（回归：旧 roe>1 特判对负数失效）"""
        df = _make_ths_df([
            {"报告日期": "2024-12-31", "营业总收入": "100.00亿", "净资产收益率": -5.0},
        ])
        monkeypatch.setattr(fetcher.ak, "stock_financial_abstract_ths",
                            lambda symbol, indicator: df)
        monkeypatch.setattr(fetcher.ak, "stock_financial_analysis_indicator",
                            lambda symbol, start_year: pd.DataFrame())

        core = fetcher._fetch_core_fields("600519", "2024")
        assert core.roe == pytest.approx(-0.05)

    def test_annual_missing_returns_empty_not_cumulative(self, monkeypatch):
        """目标年只有 9-30 累计数：核心字段留空（不静默把 9-30 当全年）"""
        df = _make_ths_df([
            {"报告日期": "2024-09-30", "营业总收入": "1000.00亿"},
        ])
        monkeypatch.setattr(fetcher.ak, "stock_financial_abstract_ths",
                            lambda symbol, indicator: df)
        monkeypatch.setattr(fetcher.ak, "stock_financial_analysis_indicator",
                            lambda symbol, start_year: pd.DataFrame())

        core = fetcher._fetch_core_fields("600519", "2024")
        assert core.revenue is None

    def test_descending_order_still_picks_correct_year(self, monkeypatch):
        """akshare 返回降序（最新在前）：仍取到目标年 12-31 而非最旧行"""
        df = _make_ths_df([
            {"报告日期": "2024-12-31", "营业总收入": "1505.60亿", "净资产收益率": 32.2},
            {"报告日期": "2023-12-31", "营业总收入": "1302.36亿", "净资产收益率": 34.9},
            {"报告日期": "2022-12-31", "营业总收入": "1241.00亿", "净资产收益率": 30.0},
        ])
        monkeypatch.setattr(fetcher.ak, "stock_financial_abstract_ths",
                            lambda symbol, indicator: df)
        monkeypatch.setattr(fetcher.ak, "stock_financial_analysis_indicator",
                            lambda symbol, start_year: pd.DataFrame())

        core = fetcher._fetch_core_fields("600519", "2024")
        assert core.revenue == pytest.approx(1505.6)
        assert core.roe == pytest.approx(0.322)


# ============================================================
# _pick_latest_year_row — 行选择（H6 回归）
# ============================================================

class TestPickLatestYearRow:
    def test_prefers_annual_row(self):
        """目标年同时有 Q1/年报 → 取 12-31 年报"""
        df = _make_ths_df([
            {"报告日期": "2024-03-31", "净利润": 100.0},
            {"报告日期": "2024-12-31", "净利润": 500.0},
        ])
        row = fetcher._pick_latest_year_row(df, "2024")
        assert row["报告日期"] == "2024-12-31"

    def test_no_annual_falls_back_to_latest_in_year(self):
        """目标年无年报 → 取目标年内最新一期（明确场景）"""
        df = _make_ths_df([
            {"报告日期": "2024-06-30", "净利润": 100.0},
            {"报告日期": "2024-09-30", "净利润": 150.0},
        ])
        row = fetcher._pick_latest_year_row(df, "2024")
        assert row["报告日期"] == "2024-09-30"

    def test_cross_year_excluded(self):
        """start_year 之后有次年数据 → 不得跨年取行"""
        df = _make_ths_df([
            {"报告日期": "2024-12-31", "净利润": 500.0},
            {"报告日期": "2025-03-31", "净利润": 200.0},
        ])
        row = fetcher._pick_latest_year_row(df, "2024")
        assert row["报告日期"] == "2024-12-31"
