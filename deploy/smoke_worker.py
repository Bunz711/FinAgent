"""Run the real queue loop and graph with an offline data source and two scripted providers."""
import time

from offline_fixture import ScriptedModel, graph, snapshot

from src.worker import main


class DelayedModel(ScriptedModel):
    def invoke(self, messages):
        time.sleep(0.05)
        return super().invoke(messages)


if __name__ == "__main__":
    graph.fetch_all = lambda *args, **kwargs: snapshot("normal")
    graph.create_llm_a = lambda config: DelayedModel("normal")
    graph.create_llm_b = lambda config: DelayedModel("normal", True)
    main()
