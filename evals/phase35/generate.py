"""Paid paired drafts. Capture before filtering, keeping 3.4 synthesis inputs."""

import argparse
import copy
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values

from evals.live import graph, run
from evals.v11.batch import CASES, DATA, annual
from src.graph.narrative import NarrativeReview, legacy_inspect


def sample(code, year):
    with patch.object(annual, "DATA", DATA):
        return annual.sample(code, year)


def generate(path):
    code, year, _ = path.name.split("-")
    raw = {}

    class Capture(NarrativeReview):
        def __init__(self, wm, *args, **kwargs):
            super().__init__(wm, legacy_inspect)

        def dimensions(self):
            raw["dimension_results"] = copy.deepcopy(self.wm.to_dict()["dimension_results"])
            super().dimensions()

        def synthesis(self, draft):
            raw["draft"] = copy.deepcopy(draft)
            return super().synthesis(draft)

    with patch.object(graph, "staged_review", Capture):
        run(path, wm=sample(code, int(year)))
    (path / "raw.json").write_text(json.dumps(raw, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=Path, required=True)
    out = parser.parse_args().live
    env = dotenv_values(".env")
    if any(env[f"LLM_{k}_MODEL"] != "deepseek-flash" for k in "AB"):
        raise ValueError("Model drift")
    out.mkdir()
    with ProcessPoolExecutor(3) as pool:
        list(pool.map(generate, [out / f"{c}-{y}-{i}" for i in range(1, 4) for c, y in CASES]))
