"""Closed grammar for single-period amounts, growth and profit cash conversion."""

import math
import re

BASE = r"(营业总收入|营业收入|营收|归母净利润|净利润|归母净利|净利)"
VALUE = r"([+-]?\d+(?:\.\d+)?)"
LINK = r"(?:约为|达到|约|达|为|是|仅为|仅约)?"
HISTORY = re.compile(r"(\d{4})年" + BASE + LINK + VALUE + "亿元")
INTERVAL = re.compile(
    r"(\d{4})年?[-—–至→](\d{4})年?"
    + BASE
    + r"(cagr|年均复合增长率|复合年增长率|复合增长率|累计增长|累计下降)"
    + LINK
    + VALUE
    + "%"
)
GAP = re.compile(BASE + r"同比增速较上年(变化|提高|下降)" + VALUE + "个百分点")
COVERAGE = re.compile(
    r"(?:经营现金流(?:净额)?对(?:归母)?净利润的?覆盖(?:率|倍数)|经营现金流(?:净额)?/(?:归母)?净利润|净现比)"
    + LINK
    + VALUE
    + "(%|倍)"
)


def compare(field, number, expected, percent=False):
    if expected is None or not math.isfinite(expected):
        return [(field, "missing_source")]
    precision = len(number.partition(".")[2])
    tolerance = (
        min(0.5 * 10**-precision, max(abs(expected) * 0.005, 0.005 if percent else 0)) + 1e-12
    )
    return [(field, "consistent" if abs(float(number) - expected) <= tolerance else "mismatch")]


def derive(wm, clause):
    ed = wm.extracted_data
    rejected = wm.metadata.evidence_audit.get("rejected", [])
    if not re.fullmatch(r"\d{4}", ed.fiscal_year or ""):
        return None
    end = int(ed.fiscal_year)

    def get(key, year):
        if key in rejected or year > end:
            return None
        values = [
            r.get("value")
            for r in getattr(ed, "history_" + key, [])
            if isinstance(r, dict) and str(r.get("year")) == str(year)
        ]
        if year == end:
            values.append(getattr(ed.core, key))
        if values and all(
            type(v) in (float, int) and math.isfinite(v) and v == values[0] for v in values
        ):
            return values[0]
        return None

    def metric(label):
        return "net_profit" if "利" in label else "revenue"

    if match := COVERAGE.fullmatch(clause.removeprefix(str(end) + "年")):
        number, unit = match.groups()
        cash, profit = get("operating_cash_flow", end), get("net_profit", end)
        ratio = cash / profit if cash is not None and profit and profit > 0 else None
        return compare(
            "cash_to_profit",
            number,
            ratio * 100 if unit == "%" and ratio is not None else ratio,
            unit == "%",
        )
    if match := HISTORY.fullmatch(clause):
        year, label, number = match.groups()
        if int(year) != end:
            key = metric(label)
            return compare(f"{key}@{year}", number, get(key, int(year)))
    if match := INTERVAL.fullmatch(clause):
        start, stop, label, kind, number = match.groups()
        key = metric(label)
        a, b = int(start), int(stop)
        base, last = get(key, a), get(key, b)
        total = kind.startswith("累计")
        field = f"{key}_{'change' if total else 'cagr'}@{a}-{b}"
        if a >= b or not base or base <= 0 or last is None or (not total and last <= 0):
            return [(field, "missing_source")]
        rate = ((last / base if total else (last / base) ** (1 / (b - a))) - 1) * 100
        if kind == "累计下降":
            if number.startswith(("-", "+")):
                return [(field, "ambiguous_sign")]
            rate = -rate
        return compare(field, number, rate, True)
    if match := GAP.fullmatch(clause):
        label, direction, number = match.groups()
        key = metric(label)
        a, b, c = [get(key, y) for y in range(end - 2, end + 1)]
        field = f"{key}_growth_gap@{end - 2}-{end}"
        if not a or a <= 0 or not b or b <= 0 or c is None:
            return [(field, "missing_source")]
        if direction != "变化" and number.startswith(("-", "+")):
            return [(field, "ambiguous_sign")]
        return compare(
            field, number, (c / b - b / a) * (-100 if direction == "下降" else 100), True
        )
    return None
