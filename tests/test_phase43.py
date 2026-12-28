import pytest

from evals.evidence import linked_sample
from src.application.planner import Plan, execute


@pytest.mark.parametrize("column,answered", [("净利润", 0), ("归属母公司净利润", 1)])
def test_provider_scope(column, answered):
    wm = linked_sample("600519", 2024)
    wm.metadata.evidence["net_profit"].update(kind="provider", document=None, column=column)
    result = execute(Plan("facts", ("cash_cover", "net_profit")), wm, "600519", "2024", steps=2)
    assert result["answered"] == answered and not result["complete"]
    assert len(result["trace"]) == answered + 1


def test_handoff_no_tool():
    assert execute(Plan("report"), None, "", "") == {"mode": "report"}
    assert execute(Plan("decline"), None, "", "")["trace"] == []
