"""Per-run lineage of core numbers. Only deterministic code constructs these records."""
import math
from copy import deepcopy
from dataclasses import asdict
from datetime import date
from decimal import Decimal

from src.models.working_memory import ExtractedData

MONEY = {"revenue", "net_profit", "operating_cash_flow"}
UNITS = {"eps": "元/股", "current_ratio": "倍", "pe_ratio": "倍"}
SCALES = {"元": 1e-8, "千元": 1e-5, "万元": 1e-4, "亿元": 1,
          "%": .01, "小数": 1, "元/股": 1, "倍": 1}


def unit(field):
    return "亿元" if field in MONEY else UNITS.get(field, "小数")


def normalized(raw, raw_unit):
    number = str(raw).strip().replace(",", "").removesuffix("%").removesuffix("亿").removesuffix("万")
    return float(Decimal(number) * Decimal(str(SCALES[raw_unit])))


def observation(code, field, period, source, column, raw, raw_unit, value, *, document=None):
    return dict(kind="document" if document else "provider", stock_code=code, field=field,
                period=period, source=source, column=column, raw=str(raw), raw_unit=raw_unit,
                multiplier=SCALES[raw_unit], value=value, unit=unit(field),
                document=document, disclosure_date=None)


def _percentage_points(raw):
    try:
        return abs(float(raw.replace(",", ""))) > 1
    except ValueError:
        return False


def provider_value(records, code, field, row, columns, period, source, value):
    if records is None or value is None:
        return
    column = next(c for c in columns if row.get(c) is not None)
    raw = str(row[column]).strip()
    raw_unit = unit(field)
    if field in MONEY:
        raw_unit = "亿元" if raw.endswith("亿") else "万元" if raw.endswith("万") else "元"
    elif raw_unit == "小数" and (raw.endswith("%") or _percentage_points(raw)):
        raw_unit = "%"
    records[field] = observation(code, field, period, source, column, raw, raw_unit, value)


def growth(current, previous):
    """Annual sample uses current / previous - 1, with both amounts in 亿元."""
    return dict(kind="derived", stock_code=current["stock_code"], field=current["field"] + "_yoy",
                period=current["period"], unit="小数", formula="current / previous - 1",
                inputs=[current, previous], disclosure_date=None,
                value=current["value"] / previous["value"] - 1)


def _check(node, code, field, year):
    if node["disclosure_date"] is not None:
        return False  # No verified disclosure feed yet.
    if (node["stock_code"] != code or node["field"] != field or node["unit"] != unit(field)
            or date.fromisoformat(node["period"]).year != year):
        return False
    if node["kind"] == "derived":
        if field not in ("revenue_yoy", "net_profit_yoy"):
            return False
        a, b = node["inputs"]
        base = field.removesuffix("_yoy")
        if not (_check(a, code, base, year) and _check(b, code, base, year - 1)):
            return False
        expected = growth(a, b)
        return (node["formula"] == expected["formula"] and node["period"] == a["period"]
                and math.isclose(node["value"], expected["value"], abs_tol=1e-12))
    raw_unit = node["raw_unit"]
    allowed = ({"元", "千元", "万元", "亿元"} if field in MONEY else
               {"%", "小数"} if unit(field) == "小数" else {unit(field)})
    if raw_unit not in allowed or not node["source"] or not node["column"]:
        return False
    if node["kind"] == "document":
        doc = node["document"]
        day = date.fromisoformat(doc["path_date"])
        url = f"https://static.cninfo.com.cn/finalpage/{day}/{doc['id']}.PDF#page={doc['page']}"
        if (not doc["id"].isdigit() or not isinstance(doc["page"], int) or doc["page"] < 1
                or doc["url"] != url or not year <= int(doc["report_year"]) <= day.year):
            return False
    elif node["kind"] != "provider" or node["document"] is not None:
        return False
    return (node["multiplier"] == SCALES[raw_unit]
            and math.isclose(node["value"], normalized(node["raw"], raw_unit), rel_tol=1e-12))


def reconcile(ed: ExtractedData, records: dict) -> tuple[dict, dict]:
    """Drop stale links. A missing citation never upgrades to a verified source."""
    accepted, missing, rejected = {}, [], []
    core = asdict(ed.core)
    for field, value in core.items():
        if value is None:
            continue
        if field not in records:
            missing.append(field)
            continue
        node = records[field]
        try:
            if node["kind"] == "derived":
                base = field.removesuffix("_yoy")
                current = node["inputs"][0]
                if current != records.get(base) or not math.isclose(current["value"], core[base], rel_tol=1e-12):
                    rejected.append(field)
                    continue
            if (math.isfinite(value) and math.isclose(node["value"], value, rel_tol=1e-12, abs_tol=1e-12)
                    and _check(node, ed.stock_code, field, int(ed.fiscal_year))):
                accepted[field] = deepcopy(node)
                continue
        except (KeyError, IndexError, ArithmeticError, ValueError, TypeError, AttributeError):
            pass
        rejected.append(field)
    return accepted, dict(linked=len(accepted), present=len(accepted)+len(missing)+len(rejected),
                          missing=missing, rejected=rejected)
