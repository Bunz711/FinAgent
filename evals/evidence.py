"""Replay frozen annual comparisons without changing their inputs or scores."""
import json
from pathlib import Path

from evals.annual import DATA, KEYS, sample
from src.data_fetcher.evidence import MONEY, growth, normalized, observation
from src.data_fetcher.period import restrict_period

LABELS = {"revenue": "营业收入", "net_profit": "归母净利润",
          "operating_cash_flow": "经营活动现金流量净额", "eps": "每股收益", "roe": "加权平均净资产收益率"}


def cell(code, year, field):
    row = DATA[code, year]
    path_date, file_id = row["source"].split("/")
    raw = row["roe_pct" if field == "roe" else field]
    unit = {1: "元", 1000: "千元"}[int(row["scale"])] if field in MONEY else (
        "%" if field == "roe" else "元/股")
    doc = dict(id=file_id, path_date=path_date, page=int(row["page"]), report_year="2024",
               url=f"https://static.cninfo.com.cn/finalpage/{row['source']}.PDF#page={row['page']}")
    return observation(code, field, f"{year}-12-31", "evals/annual.csv", LABELS[field],
                       raw, unit, normalized(raw, unit), document=doc)


def linked_sample(code, year):
    wm = sample(code, year)
    evidence = {key: cell(code, year, key) for key in LABELS}
    for key in ("revenue", "net_profit"):
        evidence[key + "_yoy"] = growth(evidence[key], cell(code, year - 1, key))
    wm.metadata.evidence = evidence
    return restrict_period(wm, str(year))


def benchmark():
    reports = []
    for code, year in KEYS:
        meta = linked_sample(code, year).metadata
        reports.append(dict(code=code, year=year, audit=meta.evidence_audit, evidence=meta.evidence))
    return dict(reports=reports, linked=sum(r["audit"]["linked"] for r in reports),
                present=sum(r["audit"]["present"] for r in reports))


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    result = benchmark()
    parser.parse_args().out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("Linked", result["linked"], "/", result["present"])
    if result["linked"] != 42 or result["present"] != 42:
        raise SystemExit("Unexpected core evidence coverage")
