"""Record the unchanged model component once per additional probe, without labels."""
import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path

from dotenv import dotenv_values

from evals.score import ROOT, read
from src.application.planner import choose
from src.graph.agents import create_llm_a
from src.models.analysis_context import AnalysisConfig
from src.utils.tracer import PipelineTracer


def capture(folder, hybrid):
    env = dotenv_values(".env")
    if env["LLM_A_BASE_URL"] != "https://api.deepseek.com" or env["LLM_A_MODEL"] != "deepseek-flash":
        raise ValueError("Expected deepseek-flash")
    model = create_llm_a(api_key=env["LLM_A_API_KEY"], base_url=env["LLM_A_BASE_URL"],
                         model=env["LLM_A_MODEL"])
    folder.mkdir()
    if hybrid:
        from evals.phase5 import cases
        items = [(key, question, wm.extracted_data.stock_code, wm.extracted_data.fiscal_year,
                  wm.extracted_data.company_name) for _, key, wm, question, *_ in cases()]
    else:
        items = [(f"{i:02}", q, "000651", "2024", "格力电器")
                 for i, (q, _) in enumerate(read(ROOT/"phase5_cases.json"), 1)]
    for key, question, code, year, company in items:
        tracer = PipelineTracer()
        tracer.start_session(code)
        start = time.monotonic()
        plan = choose(AnalysisConfig(tracer=tracer), question, code, year, company,
                      model=model, local=hybrid)
        row = dict(question=question, plan=asdict(plan), elapsed_ms=round(1000*(time.monotonic()-start), 2),
                   calls=tracer.llm_calls(), tokens=tracer.total_tokens(), missing=tracer.missing_usage())
        (folder/f"{key}.json").write_text(json.dumps(row, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=Path, required=True)
    parser.add_argument("--hybrid", action="store_true")
    args = parser.parse_args()
    capture(args.live, args.hybrid)
