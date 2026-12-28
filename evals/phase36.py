"""Replay full source fields and score the specified claim, never a sibling."""

import argparse
import copy
import json
import os
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from evals.phase35.diagnostic import ARCHIVE
from evals.phase35.generate import sample
from evals.v11.batch import DATA
from src.graph.narrative import staged_review
from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import DimensionAnalysis

# Manually selected second corpus, v1.1. Each quoted string must occur verbatim.
ARCHIVED = [
    ("000333-2023-3", "现金流对利润的覆盖倍数达 1.72 倍", "cash_to_profit", "1.72"),
    ("000333-2024-1", "现金流/净利润覆盖率达1.57倍", "cash_to_profit", "1.57"),
    ("000333-2024-2", "对应复合年化增速约 14.0%", "net_profit_cagr", "14.0"),
    ("000333-2024-3", "两年营收 CAGR 约 8.8%", "revenue_cagr", "8.8"),
    ("000651-2023-2", "经营现金流/净利润约 1.94 倍", "cash_to_profit", "1.94"),
    ("000651-2023-3", "现金流/净利润约 1.94 倍", "cash_to_profit", "1.94"),
    ("000651-2024-1", "现金流/净利润约 0.91（约 91.3%）", "cash_to_profit", "91.3"),
    ("000651-2024-2", "两年复合增速接近零（0.04%）", "revenue_cagr", "0.04"),
    ("000651-2024-3", "复合增长率约14.6%", "net_profit_cagr", "14.6"),
    (
        "002594-2023-2",
        "经营现金流 1697.25 亿元对净利润 300.41 亿元的覆盖倍数约 5.65 倍",
        "cash_to_profit",
        "5.65",
    ),
    ("002594-2024-1", "两年复合约 55.8%", "net_profit_cagr", "55.8"),
    ("002594-2024-2", "两年营收 CAGR 达 35.4%", "revenue_cagr", "35.4"),
    ("002594-2024-3", "对应 CAGR 约 35.4%", "revenue_cagr", "35.4"),
    ("600519-2023-1", "覆盖倍数约0.89", "cash_to_profit", "0.89"),
    ("600519-2024-1", "现金流/净利润约 1.07 倍", "cash_to_profit", "1.07"),
    ("600519-2024-2", "两年 CAGR 约 17.3%", "net_profit_cagr", "17.3"),
    ("600519-2024-3", "现金流/净利润约 1.07 倍", "cash_to_profit", "1.07"),
    ("600690-2024-2", "经营现金流/净利润达 1.42 倍", "cash_to_profit", "1.42"),
    ("600690-2024-3", "复合增速约12.8%", "net_profit_cagr", "12.8"),
]


def source(dimensions, quote):
    for name, v in dimensions.items():
        if name.startswith("_"):
            continue
        for key in ("summary", "key_findings", "risk_flags"):
            values = [v[key]] if key == "summary" else v[key]
            for i, text in enumerate(values):
                if quote in text:
                    return f"{name}.{key}[{i}]", text
    raise ValueError(quote)


def cases(inputs):
    for row, raw in zip(
        inputs, (ARCHIVE / "diagnostic.jsonl").read_text().splitlines(), strict=True
    ):
        d = json.loads(raw)
        assert row["run"] == d["run"]
        quote = d["text"]
        if "百分点" in quote:
            field = "profit_revenue_gap"
        elif "复合" in quote or "CAGR" in quote:
            field = "revenue_cagr" if "营收" in quote else "net_profit_cagr"
        else:
            field = "cash_to_profit"
        token = re.search(r"(\d+\.\d+)\s*(?:个百分点|倍|%)", quote)
        if field == "profit_revenue_gap":
            token = re.search(r"(\d+\.\d+)\s*个百分点", quote)
        token = token[1]
        yield (
            "diagnostic",
            row["run"],
            source(row["dimension_results"], quote),
            quote,
            field,
            token,
            d["gold"],
        )
    for run, quote, field, token in ARCHIVED:
        data = json.loads((Path(__file__).parent / "v11/runs" / run / "result.json").read_text())
        gold = (
            "contradicted"
            if run in {"000333-2024-2", "000651-2024-2", "002594-2024-1", "600690-2024-3"}
            else "supported"
        )
        yield "historical", run, source(data["dimension_results"], quote), quote, field, token, gold


def decide(run, text, quote, field, token, enabled):
    code, y, _ = run.split("-")
    wm = sample(code, int(y))
    review = staged_review(wm, AnalysisConfig(), dict(core_insight=text), contextual=enabled)
    published = review.text("source", text)
    if quote in published:
        return "original"
    parts = [p for p in re.split(r"(?<=[。！？；\n])", text) if p.strip()]
    for repair in review.audit.get("repairs", []):
        if quote not in parts[int(repair["path"].split("#")[-1])]:
            continue
        for fact in repair["facts"]:
            if (
                fact["field"] == field
                and fact["reported"] == token
                and fact["statement"] in published
            ):
                return "repaired"
    return "blocked"


def reference(run, field, quote, token):
    """Independent annual CSV oracle, rates in displayed units."""
    code, year, *_ = run.split("-")
    y = int(year)

    def amount(name, period):
        row = DATA[code, period]
        return Decimal(row[name]) * Decimal(row["scale"])

    def growth(name, start):
        return amount(name, y) / amount(name, start)

    if field == "cash_to_profit":
        percent = quote.split(token, 1)[1].strip().startswith("%")
        return amount("operating_cash_flow", y) / amount("net_profit", y) * (100 if percent else 1)
    if field == "profit_revenue_gap":
        return (growth("net_profit", y - 1) - growth("revenue", y - 1)) * 100
    return (growth(field.removesuffix("_cagr"), y - 2).sqrt() - 1) * 100


def evaluate(inputs):
    decisions = []
    for corpus, run, (path, text), quote, field, token, gold in cases(inputs):
        ref = reference(run, field, quote, token)
        tick = Decimal(1).scaleb(Decimal(token).as_tuple().exponent)
        if (abs(Decimal(token) - ref) <= tick / 2) != (gold == "supported"):
            raise ValueError(run, field, token, ref)
        for edit in ("original", "wrong", "near", "future", "forecast"):
            target = quote
            value = token
            if edit in ("wrong", "near"):
                value = "9876.54" if edit == "wrong" else str(ref.quantize(tick) + tick)
                if value == token:
                    value = str(ref.quantize(tick) - tick)
                target = quote.replace(token, value)
                assert target != quote
            changed = text.replace(quote, target)
            if edit in ("future", "forecast"):
                prefix = "2099年" if edit == "future" else "预计"
                changed = re.sub(
                    r"(^|[。！？；\n])", lambda m, prefix=prefix: m[0] + prefix, changed
                )
            result = [decide(run, changed, target, field, value, b) for b in (False, True)]
            decisions.append(
                dict(
                    corpus=corpus,
                    run=run,
                    path=path,
                    quote=target,
                    field=field,
                    token=value,
                    reference=str(ref),
                    edit=edit,
                    gold=gold
                    if edit == "original"
                    else ("contradicted" if edit in ("wrong", "near") else "insufficient"),
                    before=result[0],
                    after=result[1],
                )
            )
    return decisions


def verify_repairs(run, repairs):
    """Check every released operand and displayed value against the CSV, not the parser."""
    code, year, *_ = run.split("-")
    for entry in repairs:
        for f in entry["facts"]:
            for operand in f["inputs"]:
                row = DATA[code, operand["year"]]
                raw = Decimal(row[operand["field"]]) * Decimal(row["scale"]) / 10**8
                if int(year) < operand["year"] or abs(
                    raw - Decimal(str(operand["value"]))
                ) > Decimal("1e-9"):
                    raise ValueError(run, operand)
            token = re.search(
                r"([+-]?\d+(?:\.\d+)?)" + re.escape(f["unit"]) + r"。$", f["statement"]
            )[1]
            if f["formula"] == "identity":
                row = DATA[code, int(year)]
                expected = Decimal(row[f["field"]]) * Decimal(row["scale"]) / 10**8
            else:
                expected = reference(run, f["field"], f["statement"], token)
            if (
                abs(expected - Decimal(token))
                > Decimal(1).scaleb(Decimal(token).as_tuple().exponent) / 2
            ):
                raise ValueError(run, f["statement"], expected)


def reports(inputs):
    totals = Counter()
    for row in inputs:
        code, y, _ = row["run"].split("-")
        wm = sample(code, int(y))
        wm.dimension_results = {
            k: DimensionAnalysis(**copy.deepcopy(v)) for k, v in row["dimension_results"].items()
        }
        config = AnalysisConfig()
        staged_review(wm, config, contextual=True).dimensions()
        staged_review(wm, config, row["draft"], contextual=True).synthesis(row["draft"])
        a = wm.metadata.narrative_audit
        verify_repairs(row["run"], a.get("repairs", []))
        totals.update(
            sentences=a["sentences"], withheld=a["withheld"], repaired=len(a.get("repairs", []))
        )
        totals.update(f["field"] for r in a.get("repairs", []) for f in r["facts"])
    return totals


def run():
    inputs = [json.loads(s) for s in (ARCHIVE / "inputs.jsonl").read_text().splitlines()]
    with patch.dict(os.environ, FINAGENT_CLAIM_REVIEW="local_alias"):
        return dict(reports=reports(inputs), decisions=evaluate(inputs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    results = run()
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    print(results["reports"])
    print(Counter((r["corpus"], r["gold"], r["before"], r["after"]) for r in results["decisions"]))
