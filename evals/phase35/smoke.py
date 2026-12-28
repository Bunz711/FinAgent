"""Optional paid production-path check with independent provider usage capture."""

import argparse
import json
import os
from unittest.mock import patch

import httpx
from dotenv import dotenv_values

from evals.phase35.generate import sample
from src.graph.narrative import staged_review
from src.models.analysis_context import AnalysisConfig
from src.utils.tracer import PipelineTracer


def smoke():
    env = dotenv_values(".env")
    if (
        env["LLM_B_BASE_URL"] != "https://api.deepseek.com"
        or env["LLM_B_MODEL"] != "deepseek-flash"
    ):
        raise ValueError("Unexpected model")
    original = httpx.Response.iter_bytes
    stats = []

    def meter(self, *args, **kwargs):
        buf = b""
        for chunk in original(self, *args, **kwargs):
            buf += chunk
            if self.request.url.host == "api.deepseek.com":
                # A stream consumer can stop on [DONE] before the iterator is exhausted.
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.startswith(b"data:") and line[5:].strip().startswith(b"{"):
                        data = json.loads(line[5:])
                        if data.get("usage"):
                            stats.append(data["usage"])
                if buf.strip().startswith(b"{"):
                    try:
                        data = json.loads(buf)
                    except ValueError:
                        pass
                    else:
                        if data.get("usage"):
                            stats.append(data["usage"])
                            buf = b""
            yield chunk

    wm = sample("600519", 2024)
    config = AnalysisConfig(tracer=PipelineTracer())
    config.tracer.start_session(stock_code="600519")
    draft = {
        "one_line_summary": "经营活动现金流净额为924.64亿元。",
        "key_strengths": ["经营活动现金流净额为1亿元。"],
    }
    settings = {k: env[k] for k in ("LLM_B_MODEL", "LLM_B_BASE_URL", "LLM_B_API_KEY")}
    with (
        patch.dict(os.environ, **settings, FINAGENT_CLAIM_REVIEW="hybrid"),
        patch.object(httpx.Response, "iter_bytes", meter),
    ):
        result = staged_review(wm, config, draft).synthesis(draft)
    print(wm.metadata.narrative_audit["classification"], config.tracer.total_tokens(), stats)
    if (
        result["one_line_summary"] != draft["one_line_summary"]
        or result["key_strengths"] != []
        or len(stats) != 1
        or config.tracer.total_tokens() != stats[0]["total_tokens"]
    ):
        raise ValueError("Smoke failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    smoke()
