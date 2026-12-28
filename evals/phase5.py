"""Paired offline replay. Model responses are recorded once and never re-sampled here."""
import json
from collections import Counter
from copy import deepcopy
from math import ceil
from statistics import median
from unittest.mock import patch

from evals import annual, evidence
from evals.score import ROOT, read
from evals.v11.batch import DATA
from src.application.planner import Plan, execute, local_goal
from src.output.report_generator import render_markdown_report

ARCHIVE = ROOT.parent / "docs/architecture/phase-5"


def cases():
    frozen = {row["id"]: row for row in read(ARCHIVE.parent/"phase-4.6/runs.json")["questions"]}
    targets = {row["id"]: row["goal"] for row in read(ARCHIVE.parent/"phase-4.1/replay.json")}
    for q in read(ROOT/"questions.json"):
        code, year = q["report"].split("-")
        record = frozen[q["id"]]
        expected = targets[q["id"]] or ("revenue_yoy" if q["expected"] == "上升" else "decline")
        yield ("dev", q["id"], evidence.linked_sample(code, int(year)), q["question"], expected,
               record, 1, record["elapsed"] * 1000)
    with patch.object(annual, "DATA", DATA), patch.object(evidence, "DATA", DATA):
        wm = evidence.linked_sample("000651", 2024)
    for i, (question, target) in enumerate(read(ROOT/"phase5_cases.json"), 1):
        row = read(ARCHIVE/f"probes/{i:02}.json")
        assert row["question"] == question
        record = dict(**row["plan"], tokens=row["tokens"], missing=row["missing"])
        yield "extra", f"P{i:02}", wm, question, target, record, row["calls"], row["elapsed_ms"]


def routes():
    summaries, rows = {}, []
    for group, key, wm, question, target, record, calls, ms in cases():
        ed = wm.extracted_data
        local = local_goal(question, ed.stock_code, ed.fiscal_year, ed.company_name)
        saved = ",".join(record["goals"]) if record["mode"] == "facts" else record["mode"]
        assert not record.get("missing")
        for arm, prediction in [("rules", local or "decline"), ("model", saved), ("hybrid", local or saved)]:
            use_model = arm == "model" or (arm == "hybrid" and not local)
            rows.append(dict(group=group, id=key, arm=arm, target=target, prediction=prediction,
                             match=prediction == target, calls=calls if use_model else 0,
                             tokens=record["tokens"] if use_model else 0,
                             retained_ms=round(ms, 2) if use_model else 0))
    for group in ("dev", "extra"):
        summaries[group] = {}
        for arm in ("rules", "model", "hybrid"):
            selected = [r for r in rows if r["group"] == group and r["arm"] == arm]
            summary = {k: sum(r[k] for r in selected) for k in ("match", "calls", "tokens")}
            summary["retained_ms"] = round(sum(r["retained_ms"] for r in selected), 2)
            summary["errors"] = [r["id"] for r in selected if not r["match"]]
            summaries[group][arm] = summary
    return summaries, rows


def live_metrics(records):
    summaries = {}
    for group, key, wm, question, target, *_ in cases():
        row = records[key]
        assert row["question"] == question and not row["missing"]
        plan = row["plan"]
        actual = ",".join(plan["goals"]) if plan["mode"] == "facts" else plan["mode"]
        data = summaries.setdefault(group, dict(times=[], calls=0, tokens=0, errors=[]))
        if actual != target:
            data["errors"].append(key)
        data["times"].append(row["elapsed_ms"])
        data["calls"] += row["calls"]
        data["tokens"] += row["tokens"]
    for data in summaries.values():
        times = sorted(data.pop("times"))
        data.update(match=len(times)-len(data["errors"]), median_ms=round(median(times), 2),
                    p95_ms=times[ceil(.95*len(times))-1])
    return summaries


def answer_replay(records):
    counts = Counter()
    questions = {q["id"]: q for q in read(ROOT/"questions.json")}
    for group, key, wm, _, target, *_ in cases():
        if group != "dev":
            continue
        q = questions[key]
        ed = wm.extracted_data
        raw = records[key]["plan"]
        plan = Plan(raw["mode"], tuple(raw["goals"]), route=raw["route"])
        result = execute(plan, wm, ed.stock_code, ed.fiscal_year)
        if target == "decline":
            counts["unsupported" if plan.mode == "decline" else "error"] += 1
            continue
        if plan.goals != (target,):
            counts["error"] += 1
            continue
        item, = result["answers"]
        if target == "pe":
            counts["missing" if item["status"] == "missing_evidence" else "error"] += 1
            continue
        wm.metadata.research = result
        text = render_markdown_report(wm)
        ok = item["status"] == "answered" and all(url in text for url in q["sources"])
        if q["type"] == 3:
            ok = ok and q["expected"] in text
        else:
            ok = ok and round(item["value"], 2) == q["expected"]
            if q["type"] == 6:
                ok = ok and item["covered"] == (q["expected"] >= 1) and bool(item["limitation"])
        counts["verified" if ok else "error"] += 1
    return counts


def stress():
    # Same ordered requests, same total cap. Isolation discards each earlier lookup.
    budgets = {}
    evidence_stats = Counter()
    for code, year in evidence.KEYS:
        wm = evidence.linked_sample(code, year)
        for field, value in [("period", f"{year+1}-12-31"), ("stock_code", "999999"),
                             ("raw", "0"), ("period", f"{year}-09-30")]:
            broken = deepcopy(wm)
            broken.metadata.evidence["net_profit"][field] = value
            evidence_stats["unchecked_present"] += int(broken.extracted_data.core.net_profit is not None)
            result = execute(Plan("facts", ("net_profit", "cash_cover")), broken, code, str(year))
            evidence_stats["blocked_both"] += int(all(a["status"] == "missing_evidence"
                                                       for a in result["answers"]))
        for cap in (2, 3, 4, 6):
            for shared in (True, False):
                stats = budgets.setdefault(f"{cap}-{'shared' if shared else 'isolated'}", Counter())
                for goals in (("cash_cover", "net_profit", "revenue"),
                              ("net_profit", "eps", "cash_cover", "roe")):
                    spent = answered = 0
                    for batch in ([goals] if shared else [(g,) for g in goals]):
                        result = execute(Plan("facts", batch), wm, code, str(year), steps=cap-spent)
                        spent += len(result["trace"])
                        answered += result["answered"]
                    assert spent <= cap
                    stats.update(steps=spent, answered=answered, complete=int(answered == len(goals)))
    return dict(budgets=budgets, evidence=evidence_stats)


def evaluate():
    summary, rows = routes()
    records = read(ARCHIVE/"hybrid.json")
    return dict(routes=summary, live=live_metrics(records), answers=answer_replay(records),
                **stress(), rows=rows)


if __name__ == "__main__":
    print(json.dumps(evaluate(), ensure_ascii=False, indent=2))
