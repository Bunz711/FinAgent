from collections import Counter
from copy import deepcopy

import pytest

from evals.evidence import linked_sample
from evals.phase41 import replay
from src.application.brief import brief


@pytest.fixture
def wm():
    return linked_sample("600519", 2024)


def run(wm, *goals, steps=3):
    return brief(wm, "600519", "2024", list(goals), max_steps=steps)


def test_shared_dependencies_and_replay(wm):
    before = deepcopy(wm.metadata.evidence)
    result = run(wm, "net_profit", "cash_cover", "net_profit")
    assert len(result["trace"]) == 3
    profit, ratio = result["answers"]
    assert profit["value"] == pytest.approx(862.28146417)
    assert ratio["covered"] and ratio["value"] == pytest.approx(1.07, abs=.005)
    assert wm.metadata.evidence == before
    assert result == run(wm, "net_profit", "cash_cover")


@pytest.mark.parametrize("steps", [0, 1, 2])
def test_budget_never_publishes_uncomputed_ratio(wm, steps):
    result = run(wm, "cash_cover", "net_profit", steps=steps)
    assert len(result["trace"]) == steps
    ratio, profit = result["answers"]
    assert ratio["status"] == "budget_exhausted" and "value" not in ratio
    assert (profit["status"] == "answered") == bool(steps)


@pytest.mark.parametrize("field,value", [("stock_code", "000333"), ("period", "2024-09-30"),
                                          ("period", "2025-12-31"), ("raw", "0")])
def test_invalid_denominator_stops_early(wm, field, value):
    wm.metadata.evidence["net_profit"][field] = value
    result = run(wm, "cash_cover")
    assert result["answers"][0]["status"] == "missing_evidence"
    assert len(result["trace"]) == 1 and not result["evidence"]


@pytest.mark.parametrize("profit", [0, -1])
def test_nonpositive_profit(wm, profit):
    wm.extracted_data.core.net_profit = profit
    wm.metadata.evidence["net_profit"].update(raw=str(profit * 10**8), value=profit)
    assert run(wm, "cash_cover")["answers"][0]["status"] == "nonpositive_profit"


def test_reject_scope_and_invalid_plan(wm):
    for code, year, goals, budget in [
        ("000333", "2024", ["eps"], 1), ("600519", "2023", ["roe"], 1),
        ("600519", "2024", ["unknown"], 1), ("600519", "2024", ["eps"], -1),
    ]:
        with pytest.raises(ValueError):
            brief(wm, code, year, goals, max_steps=budget)


def test_structured_replay():
    rows = replay()
    assert Counter(r["outcome"] for r in rows) == {"pass": 40, "unsupported": 20}
    assert sum(r.get("steps", 0) for r in rows) == 52
