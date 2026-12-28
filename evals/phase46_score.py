"""Freeze the minimum evidence for paired scoring without copying raw prompts."""
import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import median

from evals.score import ROOT, read

ARCHIVE = ROOT.parent / "docs/architecture/phase-4.6"


def collect(live, fixed):
    questions = [read(live / (q["id"] + ".json")) for q in read(ROOT/"questions.json")]
    controls = {}
    for key in sorted({q["report"] for q in read(ROOT/"questions.json")}):
        folder = fixed/key
        usage = read(folder/"usage.json")
        result = read(folder/"result.json")
        tokens = [c["usage"]["total_tokens"] for c in usage["calls"]]
        assert sum(tokens) == usage["provider"] == usage["tracer"] == result["metadata"]["total_tokens"]
        metrics = result["dimension_results"].get("growth", {}).get("key_metrics", [])
        controls[key] = dict(seconds=usage["seconds"], tokens=tokens,
                             metrics=[{k: m[k] for k in ("field", "value", "unit")} for m in metrics])
    return dict(model="deepseek-flash", questions=questions, fixed=controls)


def score(data):
    reference = {row["id"]: row for row in read(ARCHIVE.parent/"phase-4.1"/"replay.json")}
    cases = {case["id"]: case for case in read(ROOT/"questions.json")}
    assert sorted(cases) == sorted(row["id"] for row in data["questions"])
    counts, paired = Counter(), Counter()
    outcomes = {}
    for row in data["questions"]:
        key = row["id"]
        case, expected = cases[key], reference[key]
        result = row["result"]
        goal = expected["goal"]
        if not goal:
            status = "unsupported_declined" if row["mode"] == "decline" else "outside_scope"
        elif row["goals"] != [goal] or row["mode"] != "facts":
            status = "route_failure"
        elif result["answers"] != [expected["answer"]] or expected["outcome"] != "pass":
            status = "answer_failure"
        elif case["type"] == 7:
            status = "missing_evidence"
        else:
            urls = {raw["document"]["url"] for node in result["evidence"].values()
                    for raw in node.get("inputs", [node])}
            status = "verified" if urls == set(case["sources"]) else "citation_failure"
        if case["type"] in (1, 2):
            metrics = data["fixed"][case["report"]]["metrics"]
            vals = [m for m in metrics if m["field"] == goal]
            unit = "亿元" if case["type"] == 1 else "%"
            def matches(m):
                return m["unit"] == unit and abs(m["value"] - case["expected"]) <= .010001
            paired["fixed"] += int(bool(vals) and all(map(matches, vals)))
            paired["questions"] += int(len(result["answers"]) == 1 and
                result["answers"][0].get("goal") == goal and
                result["answers"][0]["status"] == "answered" and matches(result["answers"][0]))
            paired["count"] += 1
        outcomes[key] = status
        counts[status] += 1
    rows, controls = data["questions"], data["fixed"].values()
    return dict(counts=counts, paired=paired, outcomes=outcomes,
                question_tokens=sum(r["tokens"] for r in rows), missing=sum(r["missing"] for r in rows),
                fixed_tokens=sum(sum(r["tokens"]) for r in controls),
                fixed_calls=sum(len(r["tokens"]) for r in controls),
                question_median_s=median(r["elapsed"] for r in rows),
                fixed_median_s=median(r["seconds"] for r in controls))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--freeze", type=Path, nargs=2, metavar=("LIVE", "FIXED"))
    args = parser.parse_args()
    if args.freeze:
        data = collect(*args.freeze)
        ARCHIVE.mkdir()
        (ARCHIVE/"runs.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(json.dumps(score(read(ARCHIVE/"runs.json")), indent=2))
