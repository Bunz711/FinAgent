"""DeepSeek streaming calibration. Only explicitly requested runs contact the API."""
import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import httpx
from dotenv import dotenv_values

from evals.baseline import graph, snapshot, AnalysisConfig, run_store


def run(out, streaming=True, wm=None):
    env = dotenv_values(".env")
    for role in ("A", "B"):
        prefix = f"LLM_{role}_"
        if env.get(prefix+"BASE_URL") != "https://api.deepseek.com":
            raise ValueError("Expected DeepSeek endpoint")
        for key in ("MODEL", "API_KEY", "BASE_URL"):
            os.environ[prefix+key] = env[prefix+key]
    out.mkdir(parents=True, exist_ok=False)
    calls = []
    original = httpx.Response.iter_bytes

    def meter(response, *args, **kwargs):
        if response.request.url.host != "api.deepseek.com":
            yield from original(response, *args, **kwargs)
            return
        record = {"http": response.status_code, "start_s": round(time.monotonic()-start, 3)}
        calls.append(record)
        buf = b""
        for chunk in original(response, *args, **kwargs):
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                    obj = json.loads(line[5:])
                    if obj.get("usage"):
                        record.update(usage=obj["usage"], model=obj.get("model"))
                    if any(c.get("delta", {}).get("content") for c in obj.get("choices", [])):
                        record.setdefault("first_content_s", round(time.monotonic()-start, 3))
            yield chunk

    trace = graph.PipelineTracer()
    trace._output_dir = out
    wm = wm or snapshot("normal")
    result = None
    config = AnalysisConfig(streaming_enabled=streaming, stream_callback=lambda e: None)
    start = time.monotonic()
    try:
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(run_store, "_DB_PATH", Path(tmp)/"db"),
              patch.object(graph, "PipelineTracer", return_value=trace),
              patch.object(httpx.Response, "iter_bytes", meter)):
            result = graph.run_analysis_on_wm(wm, config)
            saved = run_store.get_run(result.metadata.run_id)
            (out/"output.md").write_text(saved["report_md"])
            (out/"result.json").write_text(json.dumps(saved["json_data"], ensure_ascii=False, indent=2))
    finally:
        complete = bool(calls) and all("usage" in c for c in calls)
        stats = dict(seconds=round(time.monotonic()-start, 3), streaming=streaming,
                     tracer=trace.total_tokens(), memory=result.total_tokens if result is not None else None, calls=calls,
                     provider=sum(c["usage"]["total_tokens"] for c in calls) if complete else None)
        (out/"usage.json").write_text(json.dumps(stats, indent=2))
        print({k:v for k,v in stats.items() if k!="calls"}, len(calls))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("directory", type=Path)
    p.add_argument("--invoke", action="store_true")
    args = p.parse_args()
    run(args.directory, not args.invoke)
