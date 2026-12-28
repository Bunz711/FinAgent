"""Account authorized replay over a real PostgreSQL database and offline worker."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

from openpyxl import load_workbook
from sqlalchemy import text

from src.storage.accounts import revoke
from src.storage.dispatch import TaskQueue
from src.ui.streaming import StreamEvent
from src.worker import consume
from tests.test_dispatch import REQUEST, expire, simulated
from tests.test_postgres import browser, cluster, members, pg, sign_in  # noqa: F401
from web.auth import COOKIE
from web.tasks import _stream


def frames(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return [dict(line.split(": ", 1) for line in block.splitlines())
            for block in response.text.strip().split("\n\n") if block.startswith("id: ")]


def test_replay_and_exports(pg, members):
    pw, (alice, bob) = members
    q = TaskQueue(pg)
    task = q.submit(alice.id, "key", REQUEST)
    path = f"/api/v1/tasks/{task}"
    events = path + "/events"

    def compute(config, **kwargs):
        for kind, stage in [("stage_start", "growth"), ("token", "growth"),
                            ("error", "growth"), ("stage_start", "secret"), ("stage_end", "growth")]:
            config.stream_callback(StreamEvent(kind, stage, "secret", {"password": "secret"}))
        return simulated()

    assert consume(q, q.claim("worker"), engine=compute)
    with browser() as a, browser() as b:
        assert a.get(events).status_code == 401
        sign_in(a, alice.username, pw)
        sign_in(b, bob.username, pw)
        assert b.get(events).status_code == 404
        first = a.get(events)
        assert "secret" not in first.text and "模拟结果" not in first.text
        rows = frames(first)
        assert [r["id"] for r in rows] == list("12345")
        assert [r["event"] for r in rows] == ["status", "status", "stage_start", "stage_end", "status"]
        assert json.loads(rows[-1]["data"]) == {"status": "completed"}
        assert frames(a.get(events+"?after=1", headers={"Last-Event-ID": "3"})) == rows[3:]
        assert frames(a.get(events+"?after=4")) == rows[-1:]
        assert a.get(events, headers={"Last-Event-ID": "5"}).status_code == 204
        assert a.get(events+"?after=6").status_code == 409
        assert a.get(events, headers={"Last-Event-ID": "bad"}).status_code == 422
        assert frames(a.get(events)) == rows
        assert a.get(path).json()["last_seq"] == 5
        for fmt in ("markdown", "json", "excel"):
            url = path+"/export/"+fmt
            assert b.get(url).status_code == 404
            result = a.get(url)
            assert result.status_code == 200
            if fmt == "excel":
                book = load_workbook(BytesIO(result.content))
                assert len(book.sheetnames) == 5
                assert book["五维分析"]["D2"].value == "模拟结果"
            elif fmt == "markdown":
                assert "模拟结果" in result.text
            else:
                assert result.json()["extracted_data"]["stock_code"] == "600519"
        with pg.connect() as db:
            for table in ("tasks", "attempts", "runs"):
                assert db.scalar(text(f"SELECT count(*) FROM {table}")) == 1
        rid = a.get(path).json()["run_id"]
        assert a.delete("/api/history/"+rid).status_code == 200
        assert a.get(path+"/export/json").status_code == 404


def test_live_disconnect_reconnect_and_session_revoke(pg, members):
    pw, (alice, _) = members
    q = TaskQueue(pg)
    task = q.submit(alice.id, "key", REQUEST)

    async def exercise(token):
        one = _stream(q, alice.id, task, 0, token)
        assert "queued" in await anext(one)
        await one.aclose()
        claim = q.claim("real")
        assert q.heartbeat(claim, start=True)
        two = _stream(q, alice.id, task, 1, token)
        assert "running" in await anext(two)
        revoke(token)
        assert "session_expired" in await anext(two)
        await two.aclose()
        assert q.read(alice.id, task)["status"] == "running"
        assert q.cancel(alice.id, task) == "cancelling"
        assert q.finish(claim, "failed")

    with browser() as a:
        sign_in(a, alice.username, pw)
        asyncio.run(exercise(a.cookies[COOKIE]))
        sign_in(a, alice.username, pw)
        rows = frames(a.get(f"/api/v1/tasks/{task}/events?after=2"))
        assert [json.loads(r["data"])["status"] for r in rows] == ["cancelling", "cancelled"]


def test_stale_progress_and_parallel_sequence(pg, members):
    pw, (alice, _) = members
    q = TaskQueue(pg)
    task = q.submit(alice.id, "key", REQUEST)
    claim = q.claim("one")
    assert q.heartbeat(claim, start=True)
    event = StreamEvent("stage_start", "growth")
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda _: q.progress(claim, event), range(12)))
    expire(pg)
    q.progress(claim, event)
    assert q.claim("two") is None
    q.progress(claim, event)
    rows = q.events_after(alice.id, task, 0)
    assert [row.seq for row in rows] == list(range(1, 16))
    assert rows[-1].kind == "timed_out"
    with pg.begin() as db:
        db.execute(text("DELETE FROM events WHERE seq <= 5"))
    with browser() as a:
        sign_in(a, alice.username, pw)
        assert "event: reset" in a.get(f"/api/v1/tasks/{task}/events?after=1").text
