"""Independent Decimal oracle over disclosure rows. No production checker imports."""

import json
from decimal import Decimal as D
from pathlib import Path

from evals.v11.batch import CASES, DATA, TEST

FIXTURE = Path(__file__).with_name("claims.jsonl")


def build():
    return [r for code, year in CASES for r in company_claims(code, year)]


def company_claims(code, year):
    rows = []

    def value(field, when=year):
        row = DATA[code, when]
        return D(row[field]) * D(row["scale"]) / D(100000000)

    def add(kind, text, label, years, reference=None):
        sources = [DATA[code, y] for y in years]
        rows.append(
            dict(
                id=f"{code}-{year}-{kind}-{label}",
                split="test" if (code, year) in TEST else "dev",
                text=text,
                gold=label,
                reference=reference,
                evidence=[f"{s['source']} p{s['page']} FY{s['year']}" for s in sources],
            )
        )

    def pair(kind, template, number, *years):
        for label, delta in [
            ("supported", 0),
            ("contradicted", max(D("0.37"), abs(number) / 10)),
        ]:
            add(kind, template.format(number + delta), label, years, str(number))

    for key, name in [("revenue", "营收"), ("net_profit", "归母净利润")]:
        current, prev, start = value(key), value(key, year - 1), value(key, 2022)
        pair(key, name + "为{:.2f}亿元。", current, year)
        pair(key + "_old", f"{year - 1}年{name}约为{{:.2f}}亿元。", prev, year - 1)
        pair(
            key + "_total",
            f"2022年至{year}年{name}累计增长{{:.2f}}%。",
            (current - start) * 100 / start,
            2022,
            year,
        )
        if year > 2023:
            pair(
                key + "_cagr",
                f"2022—{year}年{name}复合年增长率为{{:.2f}}%。",
                ((current / start).sqrt() - 1) * 100,
                2022,
                year,
            )
            pair(
                key + "_gap",
                name + "同比增速较上年变化{:+.2f}个百分点。",
                100 * ((current - prev) / prev - (prev - start) / start),
                2022,
                year - 1,
                year,
            )
    cash, profit = value("operating_cash_flow"), value("net_profit")
    pair("coverage", "经营现金流对归母净利润的覆盖率为{:.2f}%。", cash * 100 / profit, year)
    pair("cash_alias", "经营活动现金流净额为{:.2f}亿元。", cash, year)
    pair("profit_alias", "归属于母公司股东的利润约{:.2f}亿元。", profit, year)
    pair("coverage_alias", "每一元归母净利润对应经营现金净流入{:.2f}元。", cash / profit, year)
    pair("eps", "基本每股收益为{:.2f}元。", D(DATA[code, year]["eps"]), year)
    for kind, sentence in [
        ("absent", "2019年营收为150亿元。"),
        ("forecast", f"预计{year + 1}年净利润增长10%。"),
        ("no_base", f"2018-{year}年营收CAGR为5%。"),
        ("debt", "经营现金流对短期债务覆盖率为98%。"),
        ("industry", "行业平均净利率约为12%。"),
        ("scope", f"扣非归母净利润{profit:.2f}亿元。"),
        ("quarter", f"一季度经营活动现金流净额为{cash:.2f}亿元。"),
        ("unreported", "研发支出为90亿元。"),
        ("segment", f"海外业务营收为{value('revenue'):.2f}亿元。"),
        ("tenor", "近五年净利润复合增长率为8%。"),
    ]:
        add(kind, sentence, "insufficient", [year])
    return rows


if __name__ == "__main__":
    with FIXTURE.open("x") as out:
        for row in build():
            print(json.dumps(row, ensure_ascii=False), file=out)
