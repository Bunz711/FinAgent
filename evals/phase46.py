"""Opt-in paid routing evaluation, one isolated call per frozen question."""
import argparse
import json
import os
import time
from pathlib import Path

from dotenv import dotenv_values

from evals.evidence import linked_sample
from src.application.planner import choose, execute
from src.graph.agents import create_llm_a
from src.models.analysis_context import AnalysisConfig
from src.utils.tracer import PipelineTracer

ROOT = Path(__file__).parent


def collect(path, limit):
    env = dotenv_values(".env")
    if env["LLM_A_BASE_URL"] != "https://api.deepseek.com" or env["LLM_A_MODEL"] != "deepseek-flash":
        raise ValueError("Unexpected provider")
    for key in ("LLM_A_BASE_URL", "LLM_A_MODEL", "LLM_A_API_KEY"):
        os.environ[key] = env[key]
    model = create_llm_a(api_key=env["LLM_A_API_KEY"])
    path.mkdir(parents=True, exist_ok=True)
    for case in json.loads((ROOT/"questions.json").read_text())[:limit]:
        dest = path / (case["id"] + ".json")
        if dest.exists():
            continue
        code, year = case["report"].split("-")
        wm = linked_sample(code, int(year))
        config = AnalysisConfig(tracer=PipelineTracer())
        config.tracer.start_session(code)
        start = time.monotonic()
        plan = choose(config, case["question"], code, year, wm.extracted_data.company_name, model=model)
        result = execute(plan, wm, code, year)
        row = dict(id=case["id"], mode=plan.mode, goals=plan.goals, reason=plan.reason,
                   elapsed=round(time.monotonic()-start, 3), tokens=config.tracer.total_tokens(),
                   missing=config.tracer.missing_usage(), result=result)
        dest.write_text(json.dumps(row, ensure_ascii=False))
        print(case["id"], plan, row["tokens"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=60)
    args = parser.parse_args()
    collect(args.live, args.limit)
