from decimal import Decimal as D
from evals.v11.batch import CASES, TEST, annual
from evals.v11.score import correct, gold, missing_pe, summarize


def test_company_split_and_restatement():
    assert len(CASES) == len(set(CASES)) == 9
    assert not {k[0] for k in annual.KEYS} & {k[0] for k in TEST}
    assert round(gold("600690", 2024)["revenue_yoy"],2) == D("4.29")
    assert round(gold("000651", 2024)["revenue_yoy"],2) == D("-7.26")


def test_strict_scoring():
    m = dict(field="revenue_yoy", value=-7.26, unit="%")
    def check(items):
        return correct(items, m["field"], D("-7.26"))
    assert check([m]) and check([dict(m,value=-7.25)])
    assert not check([])
    for value in (-.0726, 7.26, None, "NaN", "7.26%", -7.24):
        assert not check([m,dict(m,value=value)])
    assert not check([dict(m,unit="亿元")])


def test_missing_valuation():
    item = dict(summary="缺少PE，无法估值")
    assert missing_pe(item)
    assert not missing_pe(dict(item,key_metrics=[dict(field="pe_ratio",value=20)]))
    assert not missing_pe({})


def test_incomplete_cost():
    result = summarize([dict(core=False, structure=False, numeric={}, pe=False)])
    assert result["core"] == 0 and result["n"] == 1
    assert result["cost_per_core_pass"] is None and result["cny"] is None
