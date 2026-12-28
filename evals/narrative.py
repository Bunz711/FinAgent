"""Replay stored DeepSeek drafts through the publication rules, with no provider calls."""
import argparse
import json
from collections import Counter
from pathlib import Path

from pydantic import TypeAdapter

from src.data_fetcher.period import restrict_period
from src.graph.narrative import NarrativeReview, legacy_inspect
from src.models.working_memory import WorkingMemory


def replay(path):
    raw = json.loads(path.read_text())
    draft = raw["dimension_results"].pop("_synthesis")
    original = TypeAdapter(WorkingMemory).validate_python(raw)
    wm = restrict_period(original, original.extracted_data.fiscal_year)
    wm.dimension_results = original.dimension_results
    wm.fact_check = original.fact_check
    review = NarrativeReview(wm, legacy_inspect)
    review.dimensions()
    review.synthesis(draft)
    audit = wm.metadata.narrative_audit
    return dict(run=path.parent.name, sentences=audit["sentences"], withheld=audit["withheld"],
                summary_replaced=audit.get("summary_replaced", False),
                results=Counter(c["result"] for c in audit["checks"]))


def evaluate():
    rows = [replay(p) for p in sorted((Path(__file__).parent/"v11/runs").glob("*/result.json"))]
    if len(rows) != 27:
        raise ValueError("Expected all 27 archived runs")
    totals = {k: sum(r[k] for r in rows) for k in ("sentences", "withheld", "summary_replaced")}
    totals["affected_runs"] = sum(bool(r["withheld"]) for r in rows)
    totals["results"] = sum((r["results"] for r in rows), Counter())
    return dict(totals=totals, rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    results = evaluate()
    parser.parse_args().out.write_text(json.dumps(results, indent=2)+"\n")
    print(results["totals"])
