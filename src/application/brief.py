"""Bounded annual fact plans over a single Phase 3 snapshot."""
from dataclasses import dataclass
from math import isfinite

from src.data_fetcher.period import restrict_period
from src.models.working_memory import WorkingMemory


@dataclass(frozen=True)
class Goal:
    label: str
    inputs: tuple[str, ...]
    unit: str


GOALS = {
    "revenue": Goal("营业收入", ("revenue",), "亿元"),
    "net_profit": Goal("归母净利润", ("net_profit",), "亿元"),
    "revenue_yoy": Goal("营业收入同比", ("revenue_yoy",), "%"),
    "net_profit_yoy": Goal("归母净利润同比", ("net_profit_yoy",), "%"),
    "eps": Goal("基本每股收益", ("eps",), "元/股"),
    "roe": Goal("加权平均净资产收益率", ("roe",), "%"),
    "cash_cover": Goal("经营现金流净额 / 归母净利润", ("net_profit", "operating_cash_flow"), "倍"),
    "pe": Goal("年末市盈率", ("pe_ratio",), "倍"),
}


# Do not silently substitute total profit, generic ROE or trailing PE.
PROVIDER_COLUMNS = {
    "revenue": {"营业收入", "营业总收入"},
    "net_profit": {"归属母公司净利润", "归母净利润"},
    "net_profit_yoy": {"归属母公司净利润同比增长率", "归母净利润同比增长率"},
    "revenue_yoy": {"营业收入同比增长率", "营业总收入同比增长率"},
    "operating_cash_flow": {"经营活动产生的现金流量净额", "NETCASH_OPERATE"},
    "eps": {"基本每股收益"},
    "roe": {"加权平均净资产收益率"},
}


def _annual(node, year):
    if not node or node["period"] != f"{year}-12-31":
        return False
    if node["kind"] == "derived":
        current, previous = node["inputs"]
        return _annual(current, year) and _annual(previous, int(year) - 1)
    if node["kind"] == "provider":
        return node["column"] in PROVIDER_COLUMNS.get(node["field"], ())
    return node["kind"] == "document"


def brief(wm: WorkingMemory, code: str, year: str, goals: list[str], *, max_steps: int) -> dict:
    """Each distinct evidence lookup and each ratio calculation costs one step."""
    if type(max_steps) is not int or max_steps < 0:
        raise ValueError("步骤预算必须是非负整数")
    if not goals or any(key not in GOALS for key in goals):
        raise ValueError("需要至少一个受支持的指标")
    checked = restrict_period(wm, year)
    if not code or code != checked.extracted_data.stock_code or code != checked.report_meta.stock_code:
        raise ValueError("股票代码与快照不符")

    trace, sources, answers = [], {}, []
    seen = set()

    def lookup(field):
        if field not in seen:
            if len(trace) >= max_steps:
                return "budget_exhausted"
            node = checked.metadata.evidence.get(field)
            if _annual(node, year):
                sources[field] = node
            seen.add(field)
            trace.append(dict(tool="annual_evidence", field=field, found=field in sources))
        return None if field in sources else "missing_evidence"

    for key in dict.fromkeys(goals):
        goal = GOALS[key]
        item = dict(goal=key, label=goal.label, inputs=goal.inputs)
        answers.append(item)
        for field in goal.inputs:
            error = lookup(field)
            if error:
                item.update(status=error, field=field)
                break
            if key == "cash_cover" and field == "net_profit" and sources[field]["value"] <= 0:
                item.update(status="nonpositive_profit")
                break
        else:
            value = sources[goal.inputs[0]]["value"]
            if key == "cash_cover":
                if len(trace) >= max_steps:
                    item.update(status="budget_exhausted")
                    continue
                trace.append(dict(tool="cash_cover", inputs=goal.inputs))
                value = sources["operating_cash_flow"]["value"] / value
                if not isfinite(value):
                    item.update(status="invalid_ratio")
                    continue
                item.update(covered=value >= 1, limitation="单年比值无法证明未来现金流或持续盈利能力")
            elif goal.unit == "%":
                node = sources[key]
                if key.endswith("_yoy") and node["kind"] == "derived":
                    current, previous = (entry["value"] for entry in node["inputs"])
                    if previous <= 0:
                        item.update(status="invalid_base")
                        continue
                    item["direction"] = ("上升" if current > previous else
                                         "下降" if current < previous else "持平")
                elif key == "revenue_yoy":
                    item["direction"] = "上升" if value > 0 else "下降" if value < 0 else "持平"
                value *= 100
            if key in ("revenue", "revenue_yoy") and sources[key]["kind"] == "provider":
                item["label"] = sources[key]["column"]
            item.update(status="answered", value=value, unit=goal.unit)

    return dict(code=code, year=year, publication_dates_verified=False,
                max_steps=max_steps, trace=trace, evidence=sources, answers=answers)
