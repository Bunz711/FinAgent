"""Validate archived token totals. Input already includes cache hits, output includes reasoning."""
import json
from pathlib import Path

ARCHIVE = Path(__file__).resolve().parents[1] / "docs" / "architecture"


def read(name):
    return json.loads((ARCHIVE / name).read_text(encoding="utf-8"))


def usage_totals():
    usage = read("usage.json")
    fixed = read("phase-4.6/runs.json")["fixed"]
    if set(fixed) != set(usage["reports"]):
        raise ValueError("Report set changed")
    for key, calls in usage["reports"].items():
        if [i + o for i, o, h in calls] != fixed[key]["tokens"]:
            raise ValueError(f"Report usage drift: {key}")
        for call in calls:
            if min(call) < 0 or call[2] > call[0]:
                raise ValueError("Invalid token breakdown")
    scores = read("phase-5/scores.json")
    control = {r["id"]: r["tokens"] for r in scores["rows"] if r["arm"] == "model" and r["calls"]}
    hybrid = {k: r["tokens"] for k, r in read("phase-5/hybrid.json").items() if r["calls"]}
    for arm, totals in (("model", control), ("hybrid", hybrid)):
        if {k: i + o for k, (i, o) in usage[arm].items()} != totals:
            raise ValueError(f"Planner usage drift: {arm}")
    for name, rows, count in (
        ("model", usage["model"].values(), len(scores["rows"]) // 3),
        ("hybrid", usage["hybrid"].values(), len(scores["rows"]) // 3),
        ("reports", [call for batch in usage["reports"].values() for call in batch], len(fixed)),
    ):
        inputs, outputs, *cached = map(sum, zip(*rows, strict=True))
        yield name, inputs, outputs, cached[0] if cached else None, count


if __name__ == "__main__":
    for name, inputs, outputs, hits, n in usage_totals():
        total = inputs + outputs
        print(f"{name} n={n} input={inputs} output={outputs} cache={hits} "
              f"total={total} mean={total/n:.2f}")
