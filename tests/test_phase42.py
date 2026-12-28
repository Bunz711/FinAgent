import pytest
from langchain_core.messages import AIMessage

from src.application.planner import Plan, choose, parse_plan
from src.models.analysis_context import AnalysisConfig
from src.utils.tracer import PipelineTracer


@pytest.mark.parametrize("text", ["oops", "null", '{"mode":"facts","goals":["sql"]}',
    '{"mode":"facts","goals":["eps"],"value":100}', '{"mode":"report","goals":["eps"]}',
    '{"mode":"facts","goals":[{}]}', '{"mode":"facts","goals":["eps","eps"]}'])
def test_invalid(text):
    assert parse_plan(text).reason == "invalid_plan"


class Model:
    model_name = "fake"

    def invoke(self, messages, **kwargs):
        return AIMessage(content='{"mode":"facts","goals":["eps"]}',
                         usage_metadata=dict(input_tokens=5, output_tokens=4, total_tokens=9))


def test_planner():
    config = AnalysisConfig(tracer=PipelineTracer())
    for question in ["000333", "2023年收入"]:
        assert choose(config, question, "600519", "2024", "", model=Model()).reason == "scope"
    assert choose(config, "每股收益", "600519", "2024", "", model=Model()) == Plan("facts", ("eps",))
    assert config.tracer.total_tokens() == 9
