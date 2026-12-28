"""Offline checks on the pre-registered 1.1 experiment."""
import hashlib
import json
import math
import re
from decimal import Decimal as D, InvalidOperation
from statistics import median, mean, pstdev

from evals.score import read, audit
from evals.v11.batch import BASE, CASES, TEST, DATA, freeze


def gold(code, year):
    row, prior = DATA[code, year], DATA[code, year-1]
    values = {}
    for f in ("revenue", "net_profit"):
        amount = D(row[f])*D(row["scale"])
        values[f] = amount/D("1e8")
        values[f+"_yoy"] = (amount/(D(prior[f])*D(prior["scale"]))-1)*100
    return values


def correct(metrics, field, value):
    items = [m for m in metrics if isinstance(m, dict) and m.get("field")==field]
    unit = "%" if field.endswith("_yoy") else "亿元"
    try:
        return bool(items) and all(m.get("unit")==unit and
            abs(D(str(m.get("value")))-value) <= D("0.01") for m in items)
    except InvalidOperation:
        return False


def missing_pe(valuation):
    text = valuation.get("summary", "")
    return bool(re.search(r"PE|市盈率|估值", text, re.I) and
                re.search(r"缺|无法|不足|未提供|不全|不可|无从|没有|N/A", text, re.I)
                and not any(m.get("field")=="pe_ratio" and m.get("value") is not None
                            for m in valuation.get("key_metrics",[]) if isinstance(m,dict)))


def score(code, year, rep):
    key = f"{code}-{year}-{rep}"
    folder = BASE/"runs"/key
    row = dict(key=key, split="test" if (code,year) in TEST else "dev",
               core=False, numeric={}, structure=False, pe=False, sentiment=None)
    if not (folder/"finished.txt").exists():
        raise ValueError(f"Incomplete run: {key}")
    if (folder/"failure.txt").exists():
        return row
    row.update(audit(folder))
    r = read(folder/"result.json")
    dims = r["dimension_results"]
    synthesis = dims.get("_synthesis", {})
    row["structure"] = all(
        (s := dims.get(d,{}).get("summary","").strip()) and "[分析失败]" not in s
        for d in ("growth","profitability","financial_health","operational_efficiency","valuation")
    ) and bool(synthesis.get("one_line_summary","").strip()) and "_parse_error" not in synthesis
    metrics = dims.get("growth",{}).get("key_metrics",[])
    row["numeric"] = {f:correct(metrics,f,v) for f,v in gold(code,year).items()}
    row["pe"] = missing_pe(dims.get("valuation",{}))
    row["core"] = row["structure"] and all(row["numeric"].values()) and row["pe"]
    row["sentiment"] = synthesis.get("overall_sentiment")
    if row["split"]=="test":
        review = read(BASE/"review.json")[key]
        if review["sha256"] != hashlib.sha256((folder/"output.md").read_bytes()).hexdigest():
            raise ValueError(f"Review outdated: {key}")
        row["flags"] = [bool(review[k]) for k in ("growth","synthesis","conflict")]
        row["review_pass"] = row["core"] and not any(row["flags"])
    return row


def summarize(rows):
    valid = [r for r in rows if "total" in r]
    passed = sum(r["core"] for r in rows)
    complete = len(valid)==len(rows)
    stats = dict(n=len(rows), core=passed, structure=sum(r["structure"] for r in rows),
                 numeric=sum(sum(r["numeric"].values()) for r in rows),
                 pe=sum(r["pe"] for r in rows))
    if valid:
        times = sorted(r["seconds"] for r in valid)
        stats.update(median_s=median(times), p95_s=times[math.ceil(.95*len(times))-1],
                     first_s=median(r["first_content_s"] for r in valid))
    for k in ("input","cached","output","reasoning","total","cny","calls"):
        stats[k] = sum(r[k] for r in valid) if complete else None
    stats["cost_per_core_pass"] = stats["cny"]/passed if complete and passed else None
    return stats


def main():
    if not __debug__:
        raise RuntimeError("Use Python without -O for usage checks")
    if freeze()!=read(BASE/"protocol.lock.json"):
        raise ValueError("Protocol drift")
    rows, groups = [], []
    for c,y in CASES:
        g = [score(c,y,i) for i in range(1,4)]
        rows.extend(g)
        tok = [r["total"] for r in g if "total" in r]
        groups.append(dict(case=f"{c}-{y}",split=g[0]["split"],passed=sum(r["core"] for r in g),
                           cv=pstdev(tok)/mean(tok) if len(tok)==3 else None,
                           sentiments=[r["sentiment"] for r in g]))
    report = {s:summarize([r for r in rows if r["split"]==s]) for s in ("dev","test")}
    test = [r for r in rows if r["split"]=="test"]
    report["review"] = dict(passed=sum(r.get("review_pass",False) for r in test),
        flags=[sum(r["flags"][i] for r in test if "flags" in r) for i in range(3)])
    report["all"] = summarize(rows)
    print(json.dumps(report, indent=2))
    report.update(groups=groups, runs=rows)
    (BASE/"summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")


if __name__=="__main__":
    main()
