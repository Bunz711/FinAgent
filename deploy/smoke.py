"""Use only a random, disposable Compose project. No .env, existing database or live keys."""
import argparse
import http.cookiejar
import json
import os
import secrets
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

from configure import credentials

ROOT = Path(__file__).resolve().parents[1]


def smoke(image, load_report=None, policy=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    project = "fa-smoke-" + secrets.token_hex(8)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "FINAGENT_", "COMPOSE_"))}
    env.update(credentials(), FINAGENT_IMAGE=image, FINAGENT_PORT=str(port))
    cmd = ["docker", "compose", "--env-file", os.devnull, "-p", project,
           "-f", "compose.yaml", "-f", "deploy/smoke.yaml"]

    def compose(*args, stdin=None):
        subprocess.run([*cmd, *args], cwd=ROOT, env=env, input=stdin, text=True,
                       check=True, timeout=150)

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(path, body=None, key=None, *, client=opener):
        headers = {"Origin": origin, "Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        data = None if body is None else json.dumps(body).encode()
        with client.open(urllib.request.Request(origin + path, data, headers), timeout=15) as resp:
            raw = resp.read()
            return json.loads(raw) if raw and "application/json" in resp.headers["Content-Type"] else raw

    def ready():
        for _ in range(90):
            try:
                request("/readyz")
                return
            except OSError:
                time.sleep(1)
        raise RuntimeError("Web did not become ready")

    try:
        compose("up", "-d", "--no-build", "--scale", "worker=3" if load_report else "worker=1", "web", "worker")
        ready()
        password = secrets.token_urlsafe(30)
        compose("exec", "-T", "web", "python", "-c", """
import os, sys
from pathlib import Path
from sqlalchemy import text
from src.storage.accounts import create_user
from src.storage.postgres import get_engine
assert os.getuid() != 0 and not Path('.env').exists() and not os.getenv('LLM_A_API_KEY')
with get_engine().connect() as db:
    assert not db.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user"))
    assert db.scalar(text("SELECT version_num FROM alembic_version")) == '0008_filings'
create_user('smoketest', sys.stdin.read())
""", stdin=password)
        request("/api/auth/login", {"username": "smoketest", "password": password})
        payload = {"stock_code": "600000", "year": "2022"}
        task = request("/api/v1/tasks", payload, "same")
        assert request("/api/v1/tasks", payload, "same") == task
        path = "/api/v1/tasks/" + task["task_id"]
        for _ in range(90):
            state = request(path)
            if state["status"] not in ("queued", "running"):
                break
            time.sleep(1)
        assert state["status"] == "completed", state["status"]
        stream = request(path + "/events?after=2")
        assert b"event: stage_start" in stream and b'"completed"' in stream
        report = request(path + "/export/json")
        assert report["extracted_data"]["stock_code"] == "600000"
        diagnostics = request(path + "/trace")
        assert diagnostics["summary"]["measured_calls"] == 6
        assert diagnostics["summary"]["unknown_usage"] == 6
        assert diagnostics["wall_ms"] >= diagnostics["publication_ms"] >= 0
        assert {c["stage"] for c in diagnostics["calls"]} == {
            "growth", "profitability", "financial_health", "operational_efficiency",
            "valuation", "synthesis",
        }
        compose("restart", "web")
        ready()
        assert request(path + "/trace") == diagnostics
        assert request(path) == state and request(path + "/export/json") == report
        compose("exec", "-T", "web", "python", "-c", """
from src.storage.postgres import get_engine
from sqlalchemy import text
with get_engine().connect() as db:
    counts = [db.scalar(text('SELECT count(*) FROM ' + table))
              for table in ['tasks','attempts','runs','model_calls','events']]
    assert counts[:4] == [1, 1, 1, 6], counts
    print('tasks, attempts, reports, scripted calls, events:', counts)
""")
        print("PASS: login, deduplication, worker, SSE replay, export, Web restart")
        if load_report:
            from load_probe import measure
            measure(request, compose, opener, load_report, policy)
    except Exception:
        compose("ps", "-a")
        compose("logs", "--tail", "30", "worker", "web", "migrate")
        raise
    finally:
        # This project and its anonymous test credentials are unique to this invocation.
        compose("down", "--volumes", "--timeout", "5")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--load-report", type=Path, help="Also run a two-account burst experiment")
    parser.add_argument("--policy", choices=["fifo", "reserve", "fair_reserve"],
                        help="Measure one 12-task burst at 60 RPM in a new database")
    args = parser.parse_args()
    if args.policy and not args.load_report:
        parser.error("--policy requires --load-report")
    smoke(os.environ.get("FINAGENT_IMAGE", "finagent:local"), args.load_report, args.policy)
