from uuid import UUID

from sqlalchemy import text

from evals.evidence import linked_sample
from src.graph import agents, graph
from src.storage.dispatch import TaskQueue
from src.worker import consume
from tests.test_phase42 import Model
from tests.test_postgres import browser, cluster, members, pg, sign_in  # noqa: F401


def test_research_round_trip(pg, members, monkeypatch):
    pw, (alice, bob) = members
    monkeypatch.setenv("LLM_A_API_KEY", "test")
    monkeypatch.setattr(graph, "fetch_all", lambda code, year: linked_sample(code, int(year)))
    monkeypatch.setattr(agents, "create_llm_a", lambda config: Model())
    url = "/api/v1/tasks"
    body = dict(stock_code="600519", year="2024", question="基本每股收益是多少？")
    headers = {"Idempotency-Key": "phase45"}
    with browser() as client:
        sign_in(client, alice.username, pw)
        first = client.post(url, json=body, headers=headers)
        assert first.status_code == 202
        assert client.post(url, json=body, headers=headers).json() == first.json()
        assert client.post(url, json=dict(body, question="营收"), headers=headers).status_code == 409
        assert client.post(url, json=dict(body, question=" "), headers=headers).status_code == 422
        task = first.json()["task_id"]
        queue = TaskQueue(pg)
        claim = queue.claim("researcher")
        assert claim.request.question == body["question"]
        assert consume(queue, claim)
        assert queue.read(bob.id, UUID(task)) is None
        assert client.get(f"{url}/{task}").json()["status"] == "completed"
        assert "财务简答" in client.get(f"{url}/{task}/export/markdown").text
        meta = client.get(f"{url}/{task}/export/json").json()["metadata"]
        assert meta["total_tokens"] == 9 and meta["research"]["complete"]
        # An exact annual query should publish without consuming another model slot.
        local = client.post(url, json=dict(body, question="营收同比增长率是多少？"),
                            headers={"Idempotency-Key": "phase5-local"}).json()["task_id"]
        assert consume(queue, queue.claim("researcher"))
        assert client.get(f"{url}/{local}").json()["status"] == "completed"
        meta = client.get(f"{url}/{local}/export/json").json()["metadata"]
        assert meta["total_tokens"] == 0 and meta["research"]["route"] == "local"
        assert "上升" in client.get(f"{url}/{local}/export/markdown").text
        with pg.connect() as db:
            assert db.execute(text("SELECT stage,input_tokens,output_tokens FROM model_calls")).one() == (
                "planner", 5, 4)


def test_bad_plan_stops_before_full_analysis(monkeypatch):
    from src.models.analysis_context import AnalysisConfig
    from src.worker import prepare
    from langchain_core.messages import AIMessage

    class BadPlan(Model):
        def invoke(self, *args, **kwargs):
            return AIMessage(content='{"mode":"facts","goals":["eps"],"value":100}')

    monkeypatch.setattr(agents, "create_llm_a", lambda config: BadPlan())
    config = AnalysisConfig(question="基本每股收益", local_history=False)
    wm = graph.run_analysis_on_wm(linked_sample("600519", 2024), config)
    assert not wm.dimension_results and config.tracer.llm_calls() == 1
    assert prepare(wm)[0] == "insufficient"
    assert wm.metadata.research["reason"] == "invalid_plan"
