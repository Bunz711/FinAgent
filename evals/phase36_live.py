"""Optional paid integration pass through the production graph, one run per snapshot."""

import argparse
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from dotenv import dotenv_values

from evals.live import run
from evals.phase35.experiment import cost, reconcile
from evals.phase35.generate import CASES, sample


def execute(path):
    code, year = path.name.split("-")
    os.environ["FINAGENT_CLAIM_REVIEW"] = "local_alias"
    run(path, wm=sample(code, int(year)))


def summarize(root):
    rows = []
    for code, y in CASES:
        path = root / f"{code}-{y}"
        usage = json.loads((path / "usage.json").read_text())
        audit = json.loads((path / "result.json").read_text())["metadata"]["narrative_audit"]
        if (
            not usage["provider"]
            or usage["provider"] != usage["tracer"]
            or usage["provider"] != usage["memory"]
        ):
            raise ValueError("Missing or inconsistent usage")
        rows.append(
            dict(
                run=path.name,
                seconds=usage["seconds"],
                usage=reconcile(path, usage),
                peak_cny=sum(cost(c["usage"])["peak_cny"] for c in usage["calls"]),
                sentences=audit["sentences"],
                withheld=audit["withheld"],
                repairs=audit.get("repairs", []),
            )
        )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=Path, required=True)
    out = parser.parse_args().live
    env = dotenv_values(".env")
    if any(env[f"LLM_{k}_MODEL"] != "deepseek-flash" for k in "AB"):
        raise ValueError("Model drift")
    out.mkdir()
    with ProcessPoolExecutor(3) as pool:
        list(pool.map(execute, [out / f"{code}-{year}" for code, year in CASES]))
    (out / "summary.json").write_text(
        json.dumps(summarize(out), ensure_ascii=False, indent=2) + "\n"
    )
