"""Recover independent facts from rejected prose. Never splice model text into output."""

import math
import re

from src.graph.claim_review import SCOPE, normalize
from src.graph.derived import BASE, LINK, VALUE, compare

CASH = r"经营(?:活动)?现金流(?:量)?(?:净额)?"
PROFIT = r"(?:归母)?净利润"
AMOUNT = re.compile(f"({CASH}|{PROFIT}|营业总收入|营业收入|营收)" + LINK + VALUE + "亿元")
PAIR = re.compile(r"经营现金流(?:对|/)(?:归母)?净利润(?:的?覆盖(?:率|倍数)?)?|净现比")
IMPLICIT = re.compile(
    r"现金流/净利润(?:覆盖率)?|现金流对(?:净)?利润的覆盖倍数|现金回款对利润的覆盖倍数|现金/净利润覆盖倍数|二者比值|两者比值|覆盖倍数|覆盖"
)
RATIO = re.compile(r"(?:为约|约为|约|达|为)?" + VALUE + r"(倍|%)(?![\d%倍率元])")
GROWTH = re.compile(r"利润增速(?:高于|快于)营收(?:增速)?约?" + VALUE + "个百分点")
RELATIVE = re.compile(r"比营收(?:同比)?增速" + VALUE + r"%高出约?" + VALUE + "个百分点")
COMPOUND = re.compile(
    r"(?:两年)?" + BASE + r"(?:端)?(?:两年)?(?:cagr|复合增速|复合增长率|复合)" + LINK + VALUE + "%"
)
UNSAFE = re.compile(
    r"非归母|营业利润|利润总额|其余公司|另一家|同行业|其他公司|对手|可比|甲公司|乙公司|明细|单月|上期|同期值|去年|同业|同类|行业|板块|国内|国际|业务收入|集团外|部门|旗下|境内|区域|单体|分公司|同行|同业|同口径调整|调整后|上年|明年|往年|去年|美元|外币|港币|欧元|净额为负|若|假设|展望|计划|预算|估计|预计|预测|将达|不超过|不低于|至少|至多|不足|[<>≤≥]|不是|并非|负数|自由现金|投资现金|筹资现金|债务|利息|少数股东|非经常|近[三四五六七八九十]年"
)
YEARS = re.compile(r"(?<!\d)((?:19|20)\d\d)(?=年|[-—至→])")
LABELS = {"revenue": "营业收入", "net_profit": "归母净利润", "operating_cash_flow": "经营现金流"}


def read(wm, field, year):
    """Resolve every operand, including conflicts between current and historical rows."""
    ed = wm.extracted_data
    current = int(ed.fiscal_year)
    if year > current or field in wm.metadata.evidence_audit.get("rejected", []):
        return None
    values = [
        row.get("value")
        for row in getattr(ed, "history_" + field, [])
        if isinstance(row, dict) and str(row.get("year")) == str(year)
    ]
    if year == current:
        values.append(getattr(ed.core, field))
    if not values or not all(
        type(v) in (float, int) and math.isfinite(v) and v == values[0] for v in values
    ):
        return None
    node = wm.metadata.evidence.get(field) if year == current else None
    return dict(
        field=field,
        year=year,
        value=values[0],
        source=node["kind"] if node else ("core" if year == current else "history"),
    )


def recover(wm, text, previous=""):
    """Return only canonical facts and their numeric provenance, scoped to one field."""
    if not re.fullmatch(r"\d{4}", wm.extracted_data.fiscal_year or ""):
        return []
    end = int(wm.extracted_data.fiscal_year)
    s = normalize(text)
    if len(s) > 1500 or SCOPE.search(s) or UNSAFE.search(s) or re.search(r"\d\s+\d", text):
        return []
    years = [int(y) for y in YEARS.findall(s)]
    if any(y > end for y in years):
        return []
    out = []

    def emit(field, token, expected, unit, label, inputs, formula, context="sentence"):
        if (
            not math.isfinite(expected)
            or (float(token) * expected < 0)
            or (float(token) == 0 and expected != 0)
        ):
            return
        # Allow a single displayed decimal only within half a tick, capped at 1%.
        rounded = (
            formula != "identity"
            and len(token.partition(".")[2]) == 1
            and abs(float(token) - expected) <= min(0.05, abs(expected) * 0.01) + 1e-12
        )
        if (
            not rounded
            and compare(field, token, expected, unit in ("%", "个百分点"))[0][1] != "consistent"
        ):
            return
        displayed = f"{expected:.4f}" if rounded else token
        fact = dict(
            field=field,
            inputs=inputs,
            formula=formula,
            context=context,
            reported=token,
            unit=unit,
            statement=f"{label}{displayed}{unit}。",
        )
        if fact not in out:
            out.append(fact)

    gap, relative = GROWTH.search(s), RELATIVE.search(s)
    if "cagr" in s or "复合" in s:
        _compound(wm, s, end, years, emit)
    elif gap or relative:
        _growth_gap(wm, s, end, years, emit, gap, relative)
    elif not set(years) - {end}:
        _current(wm, s, end, previous, emit)
    return out


def _compound(wm, s, end, years, emit):
    interval = re.search(r"(\d{4})年?[-—至→](\d{4})年?", s)
    if interval:
        start, stop = map(int, interval.groups())
        if stop != end or start >= end or len(re.findall(r"\d{4}年?[-—至→]\d{4}", s)) != 1:
            return
        if set(years) - {start, end}:
            s = re.split(r"[,;](?:但|而)?(?:对比|相较|相比|较)", s)[0]
        if set(map(int, YEARS.findall(s))) - {start, end}:
            return
    elif "两年" in s and (not years or (years[-1] == end and min(years) >= end - 2)):
        start = end - 2
    else:
        return
    if re.search(r"[三四五六七八九十\d]年(?:营收|净利|复合|cagr)", re.sub(r"\d{4}年", "", s)) or (
        "两年" in s and end - start != 2
    ):
        return
    # In a single-metric history, bind an omitted CAGR subject to that metric only.
    subjects = set("net_profit" if "利" in m[0] else "revenue" for m in re.finditer(BASE, s))
    if len(subjects) == 1 and not re.search("毛利|资产|股价|每股|现金|费用率", s):
        name = LABELS[next(iter(subjects))]
        s = re.sub(r"(?<=[,(])两年(?=复合|cagr)", name + "两年", s)
    for m in COMPOUND.finditer(s):
        if m.start() and s[m.start() - 1] not in ",、(:年而":
            continue
        if "两年" not in m[0] and not interval and not re.search(r"两年.*cagr、?", s[: m.start()]):
            continue
        key = "net_profit" if "利" in m[1] else "revenue"
        a, b = read(wm, key, start), read(wm, key, end)
        if a and b and min(a["value"], b["value"]) > 0:
            rate = ((b["value"] / a["value"]) ** (1 / (end - start)) - 1) * 100
            emit(
                key + "_cagr",
                m[2],
                rate,
                "%",
                f"{start}—{end}年{LABELS[key]}复合年增长率为",
                [a, b],
                "(end/start)^(1/years)-1",
            )
    return


def _growth_gap(wm, s, end, years, emit, gap, rel):
    if (
        (years and end not in years)
        or set(years) - {end, end - 1}
        or (rel and not re.search(r"净利(?:润)?[^。]{0,65}同比", s[: rel.start()]))
    ):
        return
    inputs = [read(wm, f, y) for f in ("net_profit", "revenue") for y in (end - 1, end)]
    if all(inputs):
        p0, p1, r0, r1 = [i["value"] for i in inputs]
        if p0 > 0 and r0 > 0:
            rev = (r1 / r0 - 1) * 100
            diff = (p1 / p0 - 1) * 100 - rev
            if diff > 0 and (
                not rel or compare("revenue_yoy", rel[1], rev, True)[0][1] == "consistent"
            ):
                emit(
                    "profit_revenue_gap",
                    rel[2] if rel else gap[1],
                    diff,
                    "个百分点",
                    f"{end}年归母净利润同比增速高于营收增速",
                    inputs,
                    "profit_yoy-revenue_yoy",
                )
    return


def _current(wm, s, end, previous, emit):
    """Resolve same-year cash conversion, or retain independent amount clauses."""

    def anchors(sentence):
        found = {}
        for m in AMOUNT.finditer(sentence):
            key = (
                "operating_cash_flow"
                if "现金" in m[1]
                else ("net_profit" if "利" in m[1] else "revenue")
            )
            row = read(wm, key, end)
            if not row or compare(key, m[2], row["value"])[0][1] != "consistent" or key in found:
                return {}
            found[key] = row
        return found

    explicit = PAIR.search(s)
    implicit = IMPLICIT.search(s)
    # Avoid a substring match on a different numerator, e.g. 投资活动现金流.
    if explicit and explicit.start() and s[explicit.start() - 1] not in ",、(:年":
        explicit = None
    if explicit and implicit and implicit.start() < explicit.start():
        explicit = None
    marker = explicit or implicit
    if marker:
        ratio = RATIO.match(s, marker.end())
        if not ratio:
            return
        prefix = s[: marker.start()]
        if (
            implicit
            and not explicit
            and re.search(r"投资活动|筹资活动|营业利润|利润总额|净利润/现金流|现金及现金等价物", s)
        ):
            return
        context = "sentence"
        if (
            explicit
            and explicit[0].startswith("经营")
            and re.search("投资活动|筹资活动|营业利润|利润总额", s)
        ):
            return
        if not explicit:
            if not prefix and previous:
                prefix = normalize(previous)
                if (
                    SCOPE.search(prefix)
                    or UNSAFE.search(prefix)
                    or set(map(int, YEARS.findall(prefix))) - {end}
                ):
                    return
                context = "previous"
            if (
                marker[0] in ("二者比值", "两者比值")
                and len(re.findall(r"[+-]?\d+(?:\.\d+)?", YEARS.sub("", prefix))) != 2
            ):
                return
            if re.search(
                r"投资活动|筹资活动|货币资金|净利润除以|净利润/|营业外|负债|流动比率|股东权益",
                prefix,
            ):
                return
            if set(anchors(prefix)) != {"net_profit", "operating_cash_flow"}:
                return
            if re.search(r"营业收入|营收|毛利|资产|负债|股价|应收|每股|投资活动|筹资活动", prefix):
                return
        cash, profit = read(wm, "operating_cash_flow", end), read(wm, "net_profit", end)
        if cash and profit and profit["value"] > 0:
            amount = cash["value"] / profit["value"] * (100 if ratio[2] == "%" else 1)
            emit(
                "cash_to_profit",
                ratio[1],
                amount,
                ratio[2],
                f"{end}年经营现金流对归母净利润的覆盖率为",
                [cash, profit],
                "operating_cash_flow/net_profit",
                context,
            )
        return
    # Only self-contained amount clauses can survive a rejected sibling.
    chunks = re.split("[,、]", s)
    if len(chunks) > 1:
        for part in chunks:
            m = AMOUNT.fullmatch(part.removeprefix(str(end) + "年"))
            if m and (known := anchors(part)):
                key, row = next(iter(known.items()))
                emit(key, m[2], row["value"], "亿元", f"{end}年{LABELS[key]}为", [row], "identity")
    return
