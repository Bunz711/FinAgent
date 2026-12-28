"""Opt-in dependency pgserver; all tests use a new local, socket-only cluster."""
import json
import sqlite3
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy")
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError, IntegrityError

from src.application.analysis import AnalysisRequest, execute_analysis
from src.models.working_memory import WorkingMemory
from src.storage.import_sqlite import import_history
from src.storage.postgres import LOCAL_USER, PostgresHistory
from src.utils import run_store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def cluster():
    from importlib.util import find_spec
    spec = find_spec("pgserver")
    if not spec:
        pytest.skip("install pgserver==0.1.4 for local PostgreSQL tests")
    binaries = Path(spec.origin).parent/"pginstall"/"bin"
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="fapg-") as work:
        data = Path(work)/"db"
        ctl = [binaries/"pg_ctl", "-D", data, "-w", "-t", "15"]
        subprocess.run([binaries/"initdb", "-D", data, "-U", "postgres", "--no-locale",
                        "-E", "UTF8", "--auth-local=trust", "--auth-host=reject"], check=True)
        start = [*ctl, "-l", Path(work)/"server.log", "-o",
                 f"-k {work} -c listen_addresses=''","start"]
        subprocess.run(start, check=True)
        try:
            yield ctl, start, URL.create("postgresql+psycopg", username="postgres", database="postgres",
                             query={"host": work})
        finally:
            subprocess.run([*ctl,"stop","-m","fast"],check=True)


@pytest.fixture
def pg(cluster):
    # A separate database per test; the cluster is discarded at module exit.
    _, _, cluster = cluster
    db = "fa_"+uuid4().hex
    admin = create_engine(cluster, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.exec_driver_sql(f"CREATE DATABASE {db}")
    admin.dispose()
    engine = create_engine(cluster.set(database=db), pool_size=4, max_overflow=0)
    try:
        migrate(engine)
        yield engine
    finally:
        engine.dispose()


def migrate(engine, down=False):
    cfg = Config(str(ROOT/"alembic.ini"))
    with engine.begin() as c:
        cfg.attributes["connection"] = c
        if down:
            command.downgrade(cfg, "base")
        else:
            command.upgrade(cfg, "head")


def record():
    wm = WorkingMemory()
    wm.metadata.run_id = str(uuid4())
    wm.extracted_data.company_name = "测试"
    return wm


def test_upgrade_downgrade(pg):
    migrate(pg, down=True)
    migrate(pg)
    repo = PostgresHistory(pg, LOCAL_USER)
    rid = repo.save_run(record(),"未删除","complete")
    with pytest.raises(DBAPIError,match="Refusing"):
        migrate(pg, down=True)
    assert repo.get_run(rid)["report_md"] == "未删除"


def test_concurrent_writes_and_ownership(pg):
    owner = PostgresHistory(pg, LOCAL_USER)
    other = PostgresHistory(pg,uuid4())
    with pg.begin() as c:
        c.execute(text("INSERT INTO users VALUES (:id,'fixture','other')"), {"id":other.owner})
    def write(i):
        rid = owner.save_run(record(),f"分析 {i}","partial")
        assert owner.get_run(rid)["report_md"] == f"分析 {i}"
        return rid
    with ThreadPoolExecutor(12) as pool:
        ids = set(pool.map(write,range(60)))
    assert len(ids)==len(owner.list_runs(100))==60
    assert len(owner.list_runs(3))==3
    assert not other.list_runs()
    rid = next(iter(ids))
    assert other.get_run(rid) is None and not other.delete_run(rid)
    assert owner.delete_run(rid) and owner.get_run(rid) is None
    assert not owner.delete_run(rid)
    assert not owner.get_run("invalid")


def test_duplicate_never_overwrites(pg):
    repo = PostgresHistory(pg,LOCAL_USER)
    wm = record()
    def save(i):
        try:
            repo.save_run(wm,str(i),"complete")
            return i
        except IntegrityError:
            return None
    with ThreadPoolExecutor(8) as pool:
        wins = [i for i in pool.map(save, range(12)) if i is not None]
    assert len(wins)==1
    assert repo.get_run(wm.metadata.run_id)["report_md"] == str(wins[0])


def test_application_history_roundtrip(pg,monkeypatch):
    from fastapi.testclient import TestClient
    from web import server
    from src.storage.postgres import get_engine
    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setenv("FINAGENT_DATABASE_URL", str(pg.url))
    def fake_engine(**kw):
        assert not kw["config"].local_history
        return record()
    wm = execute_analysis(AnalysisRequest("600519"),engine=fake_engine)
    assert not run_store._DB_PATH.exists()
    with TestClient(server.app) as client:
        path = "/api/history/"+wm.metadata.run_id
        assert client.get("/api/history").json()["runs"][0]["run_id"] == wm.metadata.run_id
        assert client.get(path).json()["json_data"]["extracted_data"]["company_name"]=="测试"
        assert client.delete(path).status_code == 200
        assert client.get(path).status_code == 404
    get_engine().dispose()


def test_real_archived_sqlite_import(pg):
    samples = ROOT/"evals"/"annual-v1"
    expected = {}
    with closing(run_store._connect()) as old:
        for file in sorted(samples.glob("*/result.json")):
            data = json.loads(file.read_text())
            meta,ed = data["metadata"],data["extracted_data"]
            md = (file.parent/"output.md").read_text()
            old.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)", (
                meta["run_id"],ed["stock_code"],ed["company_name"],ed["fiscal_year"],
                meta["timestamp"],"complete",md,file.read_text()))
            expected[meta["run_id"]] = (data,md)
        old.commit()
    src = run_store._DB_PATH
    before = src.read_bytes()
    assert import_history(src,pg)==dict(source=6,inserted=6,unchanged=0,committed=False)
    with pg.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM runs"))==0
    assert import_history(src,pg,apply=True)["inserted"]==6
    assert import_history(src,pg,apply=True)["unchanged"]==6
    assert before==src.read_bytes()
    repo = PostgresHistory(pg,LOCAL_USER)
    assert repo.list_runs()==[]
    with pg.connect() as c:
        rows = c.execute(text("SELECT id,legacy_id,json_data,report_md FROM runs")).all()
    assert len(rows)==6
    for ident,old_id,data,md in rows:
        assert (data,md)==expected[old_id]
        assert not repo.get_run(str(ident)) and not repo.delete_run(str(ident))


def test_import_rolls_back_all_on_conflict(pg):
    wm = record()
    run_store.save_run(wm,"original")
    import_history(run_store._DB_PATH,pg,apply=True)
    with closing(sqlite3.connect(run_store._DB_PATH)) as old:
        old.execute("DELETE FROM runs")
        old.executemany("INSERT INTO runs(run_id,json_data) VALUES (?,?)",
                        [("new","{}"),(wm.metadata.run_id,"{}")])
        old.commit()
    with pytest.raises(ValueError,match="Conflicting"):
        import_history(run_store._DB_PATH,pg,apply=True)
    with pg.connect() as c:
        assert c.execute(text("SELECT report_md FROM runs")).scalars().all()==["original"]


def test_task_constraints_and_atomic_rollback(pg):
    task = uuid4()
    with pg.begin() as c:
        c.execute(text("""INSERT INTO tasks(id,owner_id,idempotency_key,request,status)
            VALUES (:id,:owner,'one','{}','running')"""),dict(id=task,owner=LOCAL_USER))
    with pytest.raises(IntegrityError),pg.begin() as c:
        c.execute(text("""INSERT INTO tasks(id,owner_id,idempotency_key,request,status)
            VALUES (:id,:owner,'one','{}','queued')"""),dict(id=uuid4(),owner=LOCAL_USER))
    with pytest.raises(IntegrityError),pg.begin() as c:
        c.execute(text("UPDATE tasks SET status='completed' WHERE id=:id"),{"id":task})
        c.execute(text("INSERT INTO events(task_id,seq,kind,payload) VALUES (:id,1,'done','{}')"),
                  {"id":task})
        for attempt in (1,2):
            c.execute(text("""INSERT INTO attempts(task_id,attempt_no,worker,lease_until)
                VALUES (:id,:n,'local',now())"""),dict(id=task,n=attempt))
    with pg.connect() as c:
        assert c.scalar(text("SELECT status FROM tasks"))=="running"
        assert not c.scalar(text("SELECT count(*) FROM events"))
        assert not c.scalar(text("SELECT count(*) FROM attempts"))


def test_recovery_after_abrupt_stop(pg,cluster):
    ctl, start, _ = cluster
    store = PostgresHistory(pg,LOCAL_USER)
    rid = store.save_run(record(),"committed","complete")
    conn = pg.connect()
    conn.execute(text("UPDATE runs SET report_md='uncommitted'"))
    # Only the module-private temporary PostgreSQL instance can be stopped here.
    subprocess.run([*ctl, "stop", "-m", "immediate"],check=True)
    subprocess.run(start,check=True)
    conn.invalidate()
    conn.close()
    pg.dispose()
    assert store.get_run(rid)["report_md"]=="committed"


def test_web_to_graph_single_write(pg,monkeypatch,tmp_path):
    from fastapi.testclient import TestClient
    from evals.baseline import ScriptedModel, snapshot, graph
    from langchain_core.messages import AIMessageChunk
    from src.storage.postgres import get_engine
    from web import server

    class Replay(ScriptedModel):
        def stream(self,messages):
            yield AIMessageChunk(content=self.invoke(messages).content)

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "_jobs", {})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FINAGENT_DATABASE_URL",str(pg.url))
    monkeypatch.setenv("LLM_A_API_KEY","offline")
    monkeypatch.setenv("LLM_B_API_KEY","offline")
    monkeypatch.setattr(graph,"fetch_all",lambda *a,**kw:snapshot("normal"))
    monkeypatch.setattr(graph,"create_llm_a",lambda cfg:Replay("timeout"))
    monkeypatch.setattr(graph,"create_llm_b",lambda cfg:Replay("timeout",True))
    with TestClient(server.app) as client:
        body = client.get("/api/analyze?stock=600000").text
        assert "event: report_data" in body
        rows = client.get("/api/history").json()["runs"]
        assert len(rows)==1 and rows[0]["status"]=="partial"
        assert rows[0]["run_id"] in body
    assert not run_store._DB_PATH.exists()
    get_engine().dispose()


def test_alembic_cli_and_history_cli(pg,monkeypatch):
    import os
    import sys
    from src import main

    migrate(pg, down=True)
    env = dict(os.environ, FINAGENT_DATABASE_URL=str(pg.url))
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                   cwd=ROOT, env=env, check=True)
    rid = PostgresHistory(pg,LOCAL_USER).save_run(record(),"CLI result","complete")
    monkeypatch.setenv("FINAGENT_DATABASE_URL",str(pg.url))
    monkeypatch.setattr(sys,"argv",["finagent","--history-get",rid])
    from contextlib import redirect_stdout
    from io import StringIO
    output = StringIO()
    with redirect_stdout(output):
        main.main()
    assert output.getvalue().strip()=="CLI result"


@pytest.fixture
def members(pg, monkeypatch, tmp_path):
    import secrets
    from web import server, auth
    from src.storage import accounts
    from src.storage.postgres import get_engine
    from src.tools import calculator
    monkeypatch.setenv("FINAGENT_AUTH_MODE", "accounts")
    monkeypatch.setenv("FINAGENT_DATABASE_URL", str(pg.url))
    monkeypatch.setenv("FINAGENT_ORIGIN","https://testserver")
    monkeypatch.setenv("LLM_A_API_KEY","offline")
    monkeypatch.setattr(server,"API_TOKEN","old-shared")
    monkeypatch.setattr(server,"_jobs",{})
    monkeypatch.setattr(calculator,"_BENCHMARK_FILE",tmp_path/"bench.json")
    monkeypatch.setattr(calculator,"_BENCHMARK_CACHE",None)
    auth._attempts.clear()
    pw = secrets.token_urlsafe(24)
    users = [accounts.create_user(name,pw,role) for name,role in
             (("alice","user"),("bob","admin"))]
    yield pw,users
    auth._attempts.clear()
    get_engine().dispose()


def browser():
    from fastapi.testclient import TestClient
    from web.server import app
    return TestClient(app,base_url="https://testserver",headers={"origin":"https://testserver"})


def sign_in(client,name,password):
    r = client.post("/api/auth/login",json={"username":name,"password":password})
    assert r.status_code == 200
    assert all(v in r.headers["set-cookie"].lower() for v in ("httponly","secure","samesite=strict"))
    return r.json()


def test_session_lifecycle(pg,members):
    from web.auth import COOKIE
    pw,users = members
    with browser() as client:
        assert client.get("/api/history?token=old-shared").status_code==401
        assert client.get("/api/health",headers={"Authorization":"Bearer old-shared"}).status_code==401
        assert client.get("/server.py").status_code==404
        assert client.post("/api/auth/login",json={"username":"alice","password":"wrong"}).status_code==401
        assert sign_in(client,"Alice",pw)==dict(username="alice",role="user")
        token = client.cookies[COOKIE]
        with pg.connect() as db:
            assert pw not in db.scalar(text("SELECT password_hash FROM credentials LIMIT 1"))
            assert db.scalar(text("SELECT digest FROM sessions")) != token.encode()
        assert client.get("/api/auth/me").json()["username"]=="alice"
        assert client.post("/api/auth/logout",headers={"origin":"https://other.invalid"}).status_code==403
        assert client.post("/api/auth/logout").status_code==200
        assert client.get("/api/health",headers={"Cookie":f"{COOKIE}={token}"}).status_code==401
        sign_in(client,"alice",pw)
        with pg.begin() as db:
            db.execute(text("UPDATE sessions SET expires_at=now()-interval '1 minute'"))
        assert client.get("/api/history").status_code==401
        sign_in(client,"alice",pw)
        with pg.begin() as db:
            db.execute(text("UPDATE credentials SET enabled=false WHERE user_id=:id"),dict(id=users[0].id))
        assert client.get("/api/health").status_code==401


def test_resource_matrix(pg,members,monkeypatch):
    from web import server
    from evals.baseline import snapshot
    from src.application.history import configured_history
    pw,(alice,bob) = members
    with pytest.raises(ValueError):
        configured_history()
    with browser() as a,browser() as b:
        sign_in(a,alice.username,pw)
        sign_in(b,bob.username,pw)
        monkeypatch.setattr("src.graph.analyze_with_langgraph",lambda **kw:snapshot("normal"))
        response = a.get(f"/api/analyze?stock=600000&owner_id={bob.id}")
        assert "event: report_data" in response.text
        jid = next(iter(server._jobs))
        rid = a.get("/api/history").json()["runs"][0]["run_id"]
        assert not b.get("/api/history").json()["runs"]
        assert a.get("/api/history/"+rid).status_code==200
        assert b.get("/api/history/"+rid).status_code==404
        assert b.delete("/api/history/"+rid).status_code==404
        assert b.post("/api/stop?job_id="+jid).status_code==404
        for fmt in ("excel","markdown","json"):
            url = f"/api/export/{fmt}?job_id={jid}"
            assert b.get(url).status_code==404
            assert a.get(url).status_code==200
        live,job = server._new_job(owner=alice.id)
        assert b.get("/api/health").json()["running_jobs"]==0
        assert a.get("/api/health").json()["running_jobs"]==1
        assert b.post("/api/stop?job_id="+live).status_code==404
        assert not job["cancel_event"].is_set()
        assert a.get("/api/stop?job_id="+live).status_code==405
        assert a.post("/api/stop?job_id="+live).json()["cancelled"]
        assert job["cancel_event"].is_set()
        assert a.delete("/api/history/"+rid,headers={"origin":"https://other.invalid"}).status_code==403
        assert a.delete("/api/history/"+rid).status_code==200
        assert a.get("/api/analyze?stock=600000",headers={"origin":"https://other.invalid"}).status_code==403
        path = "/api/benchmarks/test"
        payload = {"metrics":{"roe":.2}}
        assert a.post(path,json=payload).status_code==403
        assert b.post(path,json=payload).status_code==200
        assert a.delete(path).status_code==403
        assert b.delete(path).status_code==200


def test_provisioning_and_throttle(members):
    from src.storage import accounts
    pw,_ = members
    with pytest.raises(ValueError):
        accounts.create_user("alice",pw)
    with pytest.raises(ValueError):
        accounts.create_user("new","too short")
    with browser() as c:
        for _ in range(10):
            assert c.post("/api/auth/login",json={"username":"unknown","password":"test"}).status_code==401
        assert c.post("/api/auth/login",json={"username":"alice","password":pw}).status_code==429


def test_sse_revocation_and_login_privacy(pg,members,monkeypatch):
    from evals.baseline import snapshot
    from web.auth import COOKIE
    from src.storage.accounts import revoke
    pw,_ = members
    with browser() as client:
        response = client.post("/api/auth/login",json={"password":pw})
        assert response.status_code==422 and pw not in response.text
        assert client.get("/login").status_code==200
        assert client.get("/js/login.js").status_code==200
        sign_in(client,"alice",pw)
        token = client.cookies[COOKIE]

        def revoked(**kwargs):
            revoke(token)
            return snapshot("normal")

        monkeypatch.setattr("src.graph.analyze_with_langgraph", revoked)
        monkeypatch.setenv("LLM_A_API_KEY","offline")
        client.headers.pop("origin")
        url = "/api/analyze?stock=600000"
        assert client.get(url).status_code==403
        response = client.get(url,headers={"Sec-Fetch-Site":"same-origin",
            "Sec-Fetch-Mode":"cors","Accept":"text/event-stream"})
        assert "登录已失效" in response.text and "event: report_data" not in response.text
        assert response.headers["Cache-Control"]=="no-store"


def test_cli_owner_history(pg,members,monkeypatch,capsys):
    import sys
    from src import main
    from src.storage.postgres import PostgresHistory
    pw,(alice,bob) = members
    rid = PostgresHistory(pg,alice.id).save_run(record(),"private report","complete")
    monkeypatch.setenv("FINAGENT_AUTH_MODE","accounts")
    monkeypatch.setenv("FINAGENT_DATABASE_URL",str(pg.url))
    monkeypatch.setattr("getpass.getpass",lambda _:pw)
    monkeypatch.setattr(sys,"argv",["finagent","--username",bob.username,"--history-get",rid])
    with pytest.raises(SystemExit):
        main.main()
    assert "private report" not in capsys.readouterr().out
    monkeypatch.setattr(sys,"argv",["finagent","--username",alice.username,"--history-get",rid])
    main.main()
    assert "private report" in capsys.readouterr().out


def test_account_stream_hides_internal_errors(members, monkeypatch):
    from web import server
    from src.ui.streaming import StreamEvent
    pw, _ = members

    def failed(request, **kwargs):
        kwargs["on_event"](StreamEvent(event_type="error", message="private detail"))
        return WorkingMemory(errors=["private detail"])

    monkeypatch.setattr(server, "execute_analysis", failed)
    with browser() as client:
        sign_in(client, "alice", pw)
        response = client.get("/api/analyze?stock=600000")
        assert "event: analysis_error" in response.text
        assert "分析环节发生错误" in response.text
        assert "请检查股票代码" in response.text
        assert "private detail" not in response.text
