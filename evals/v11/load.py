"""Loopback FastAPI/SSE benchmark with real graph and fixed offline I/O."""
import asyncio
import json
import math
import os
import resource
import secrets
import socket
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from statistics import median
from unittest.mock import patch

import httpx
import uvicorn
from langchain_core.messages import AIMessageChunk

from evals.baseline import graph, run_store, ScriptedModel, snapshot

with patch("dotenv.load_dotenv", return_value=False):
    from web import server

ROOT = Path(__file__).resolve().parent


class Replay(ScriptedModel):
    def stream(self, messages):
        time.sleep(.04)
        yield AIMessageChunk(content=self.invoke(messages).content)


def fetch(code, year=None):
    time.sleep(.02)
    wm = snapshot("normal")
    wm.extracted_data.stock_code = wm.report_meta.stock_code = code
    return wm


async def request(client, n):
    stock = str(600000+n)
    start = time.perf_counter()
    status = "other"
    try:
        r = await client.get("/api/analyze", params={"stock": stock})
        r.raise_for_status()
        event = ""
        for line in r.text.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            if line.startswith("data:") and event == "analysis_error" and "并发分析数已达上限" in line:
                status = "limit"
            if line.startswith("data:") and event == "report_data":
                data = json.loads(line[5:])
                if data["extracted_data"]["stock_code"] != stock:
                    status = "mismatch"
                elif len(data["dimension_results"]) == 6 and data["fact_check"]["verified_count"] == 5:
                    status = "ok"
    except (httpx.HTTPError, ValueError, KeyError) as e:
        status = type(e).__name__
    return dict(n=n, status=status, ms=round(1000*(time.perf_counter()-start), 2))


async def measure():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    app = uvicorn.Server(uvicorn.Config(server.app, log_level="error", access_log=False))
    task = asyncio.create_task(app.serve(sockets=[sock]))
    while not app.started:
        if task.done():
            await task
            raise RuntimeError("startup failed")
        await asyncio.sleep(.01)
    groups = []
    try:
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10,
                headers={"Authorization": "Bearer "+server.API_TOKEN}) as client:
            check = await request(client, 0)
            if check["status"] != "ok":
                raise RuntimeError(check)
            for c in (1,5,10,20):
                start, cpu = time.perf_counter(), time.process_time()
                rows = []
                for wave in range(20):
                    rows.extend(await asyncio.gather(*(
                        request(client, 1000*c+wave*c+i) for i in range(c))))
                elapsed = time.perf_counter()-start
                ok = sorted(r["ms"] for r in rows if r["status"] == "ok")
                groups.append(dict(concurrency=c, rows=rows, counts=Counter(r["status"] for r in rows),
                    elapsed=round(elapsed,3), cpu_seconds=round(time.process_time()-cpu,3),
                    rss_high_water_mb=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss /
                        (1048576 if sys.platform=="darwin" else 1024),1),
                    ok_per_second=round(len(ok)/elapsed,2), median_ms=median(ok) if ok else None,
                    p95_ms=ok[math.ceil(.95*len(ok))-1] if ok else None))
    finally:
        app.should_exit = True
        await task
    return groups


if __name__ == "__main__":
    with (tempfile.TemporaryDirectory() as tmp, patch.object(run_store, "_DB_PATH", Path(tmp)/"db"),
          patch.dict(os.environ, {"LLM_A_API_KEY":"offline", "LLM_B_API_KEY":"offline"}),
          patch.object(server, "API_TOKEN", secrets.token_hex(24)),
          patch.object(server, "MAX_CONCURRENT_ANALYSES", 3),
          patch.object(graph, "fetch_all", fetch),
          patch.object(graph, "create_llm_a", lambda config: Replay("normal")),
          patch.object(graph, "create_llm_b", lambda config: Replay("normal", True))):
        os.chdir(tmp)
        result = asyncio.run(measure())
        (ROOT/"load.json").write_text(json.dumps(result, indent=2)+"\n")
