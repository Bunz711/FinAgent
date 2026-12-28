"""Structured-goal replay. No natural-language routing or paid calls."""
import argparse
import json
from pathlib import Path

from evals.evidence import linked_sample
from src.application.brief import GOALS, brief


def replay():
    cases = json.loads(Path(__file__).with_name("questions.json").read_text())
    rows = []
    for case in cases:
        kind = case["type"]
        goal = {1: case["rule"], 2: case["rule"], 5: "roe" if "ROE" in case["question"] else "eps",
                6: "cash_cover", 7: "pe"}.get(kind)
        row = dict(id=case["id"], goal=goal, outcome="unsupported")
        rows.append(row)
        if not goal:
            continue
        code, year = case["report"].split("-")
        result = brief(linked_sample(code, int(year)), code, year, [goal], max_steps=3)
        answer, = result["answers"]
        if kind == 7:
            ok = answer["status"] == "missing_evidence" and "value" not in answer
        else:
            urls = set()
            for node in result["evidence"].values():
                for raw in node.get("inputs", [node]):
                    urls.add(raw["document"]["url"])
            ok = (answer["status"] == "answered" and urls == set(case["sources"])
                  and round(answer["value"], 2) == case["expected"])
            if kind == 6:
                ok = ok and bool(answer.get("limitation")) and answer.get("covered") == (case["expected"] >= 1)
        row.update(outcome="pass" if ok else "fail", steps=len(result["trace"]), answer=answer)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", nargs=2, metavar=("CODE", "YEAR"))
    parser.add_argument("--goals", nargs="+", choices=GOALS, default=["net_profit", "cash_cover"])
    parser.add_argument("--steps", type=int, default=3)
    args = parser.parse_args()
    if args.sample:
        code, year = args.sample
        output = brief(linked_sample(code, int(year)), code, year, args.goals, max_steps=args.steps)
    else:
        output = replay()
    print(json.dumps(output, ensure_ascii=False, indent=2))
    if not args.sample and any(row["outcome"] == "fail" for row in output):
        raise SystemExit(1)
