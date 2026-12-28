"""Deterministic pre-publication checks for financial numbers in generated prose."""
import copy
import math
import re
import unicodedata
from dataclasses import replace

from src.data_fetcher.evidence import MONEY, unit
from src.graph import claim_review
from src.graph.contextual import recover
from src.models.working_memory import WorkingMemory

ALIASES = {
    "revenue": ("营业总收入", "营业收入", "营收", "revenue"),
    "net_profit": ("归属于上市公司股东的净利润", "归母净利润", "归母净利", "净利润", "net profit"),
    "roe": ("加权平均净资产收益率", "净资产收益率", "roe"),
    "gross_margin": ("销售毛利率", "毛利率", "gross margin"),
    "net_margin": ("销售净利率", "净利率", "net margin"),
    "debt_ratio": ("资产负债率", "debt ratio"),
    "eps": ("基本每股收益", "每股收益", "eps"),
    "operating_cash_flow": ("经营活动产生的现金流量净额", "经营现金流净额", "经营现金流"),
    "pe_ratio": ("市盈率", "pe"),
    "current_ratio": ("流动比率",),
}
NAMES = {name: key for key, aliases in ALIASES.items() for name in aliases}
METRIC = re.compile("|".join(sorted(NAMES, key=len, reverse=True)))
NUMBER = re.compile(r"([+\-]?\d+(?:\.\d+)?)\s*(个百分点|万亿元|亿元|万元|元/股|元|亿|万|%|倍)?")
YEAR = re.compile(r"(?<!\d)([12]\d{3})\s*年")
UNSUPPORTED = re.compile(r"百分之|[零一二三四五六七八九十百千万点两]+(?:成|亿元|万元|倍|个百分点)|"
                         r"上年同期为|去年|上年度|上一年|明年|预计|预测|同行|行业平均|行业均值|季度|半年|美元|港元|欧元|人民币以外|上年|去年|未来|预期|预测|扣非|环比|复合|百分点")
DOWN = re.compile(r"下降|下滑|减少|降低|回落|负增长|同比降")
GROWTH = re.compile(r"同比|增速|增长|上升|增加|growth|yoy")
SCALE = {"亿元": 1, "亿": 1, "万元": 1e-4, "万": 1e-4, "元": 1e-8, "万亿元": 1e4}
SENTIMENTS = ("positive", "neutral", "cautious", "concern", "negative")
WITHHELD = "该项数字未通过核验，已隐藏。"


def _claim(wm, context, token, suffix):
    matches = list(METRIC.finditer(context))
    if len(matches) != 1:
        return None, "ambiguous_metric"
    match = matches[0]
    field = NAMES[match.group()]
    tail = context[match.end():]
    falling = DOWN.search(tail)
    change = falling or GROWTH.search(tail)
    if change:
        if field not in ("revenue", "net_profit") or suffix != "%":
            return field, "unsupported_change"
        field += "_yoy"
    if re.search(r"不低于|超过|不足|低于|高于|小于|大于|[<>]|环比|复合|占比|贡献|目标|相较", context):
        return field, "unsupported_relation"
    if field in MONEY:
        factor = SCALE.get(suffix)
    elif field == "eps":
        factor = 1 if suffix in ("元", "元/股") else None
    elif unit(field) == "倍":
        factor = 1 if suffix in ("倍", None) else None
    else:
        factor = .01 if suffix == "%" else None
    if factor is None:
        return field, "unsupported_unit"
    expected = getattr(wm.extracted_data.core, field)
    if expected is None or not math.isfinite(expected):
        return field, "missing_source"
    if field in wm.metadata.evidence_audit.get("rejected", []):
        return field, "invalid_evidence"
    if field.endswith("_yoy"):
        ed = wm.extracted_data
        base = field.removesuffix("_yoy")
        previous = next((r.get("value") for r in getattr(ed, "history_"+base)
                         if r.get("year") == str(int(ed.fiscal_year)-1)), None)
        current = getattr(ed.core, base)
        if isinstance(previous, (float, int)) and previous > 0 and current is not None:
            if not math.isclose(current / previous - 1, expected, abs_tol=.0001):
                return field, "conflicting_growth"
    value = float(token) * factor
    if falling:
        if token.startswith(("+", "-")):
            return field, "ambiguous_sign"
        value = -value
    # Allow rounding at the displayed precision, never a percentage-point rescaling guess.
    places = len(token.partition(".")[2])
    tolerance = min(.5 * 10**-places * factor, abs(expected)*.005) + 1e-12
    if abs(value - expected) > tolerance:
        return field, "mismatch"
    return field, "consistent"


def legacy_inspect(wm, text):
    """Return (field, result) per number, withholding ambiguous periods and units."""
    normalized = unicodedata.normalize("NFKC", text).lower().replace("−", "-")
    normalized = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", normalized)
    if any(y != wm.extracted_data.fiscal_year for y in YEAR.findall(normalized)):
        return [(None, "wrong_period")]
    normalized = YEAR.sub("", normalized)
    if UNSUPPORTED.search(normalized) and (re.search(r"\d", normalized) or
                                         re.search(r"百分之|[一二三四五六七八九十两]+(?:成|亿元|万元|倍|个百分点)", normalized)):
        return [(None, "unsupported_context")]
    results = []
    for clause in re.split(r"[。;!？?\n]", normalized):
        offset = 0
        for number in NUMBER.finditer(clause):
            context = clause[offset:number.start()]
            results.append(_claim(wm, context, *number.groups()))
            offset = number.end()
    return results


def inspect_text(wm, text):
    return claim_review.inspect(wm, text, legacy_inspect)


def staged_review(wm, config, draft=None, invoke=None, *, contextual=False):
    """Collect aliases without mutating the draft. Never ask a model to approve values."""
    mode = "injected" if invoke else claim_review.mode(config)
    if mode == "local_alias":
        invoke = claim_review.local_labels
    elif mode not in ("hybrid", "injected"):
        return NarrativeReview(wm)
    candidates = {}
    scratch = replace(
        wm,
        metadata=replace(wm.metadata, narrative_audit={}),
        dimension_results=copy.deepcopy(wm.dimension_results)
        if draft is None
        else wm.dimension_results,
    )
    probe = NarrativeReview(
        scratch, lambda w, t: claim_review.inspect(w, t, legacy_inspect, collect=candidates)
    )
    if draft is None:
        probe.dimensions()
    else:
        probe.synthesis(draft)
    try:
        approved, status = claim_review.resolve(
            candidates, invoke or (lambda texts: claim_review.classify(config, texts))
        )
    except Exception as exc:
        # Optional provider failure must not publish unverified aliases or log prompts.
        approved, status = {}, type(exc).__name__
    review = NarrativeReview(wm, lambda w, t: claim_review.inspect(w, t, legacy_inspect, approved))
    review.contextual = contextual and mode == "local_alias"
    review.audit.setdefault("classification", []).append(
        dict(
            stage="dimensions" if draft is None else "synthesis",
            candidates=len(candidates),
            resolved=len(approved),
            status=status,
            mode=mode,
        )
    )
    return review


def _confidence(value):
    return value if isinstance(value, (float, int)) and 0 <= value <= 1 else 0.0


class NarrativeReview:
    def __init__(self, wm: WorkingMemory, checker=inspect_text):
        self.contextual = False
        self.checker = checker
        self.wm = wm
        self.audit = wm.metadata.narrative_audit
        if not self.audit:
            self.audit.update(checked=0, consistent=0, withheld=0, sentences=0, checks=[])

    def text(self, path, value):
        if not isinstance(value, str):
            return self._sentence(path, value)
        parts = [part for part in re.split(r"(?<=[。！？；\n])", value) if part.strip()]
        retained = []
        previous = ""
        for i, part in enumerate(parts):
            location = f"{path}#{i}"
            result = self._sentence(location, part)
            if result != WITHHELD:
                retained.append(result)
                previous = part
                continue
            if self.contextual:
                facts = recover(self.wm, part, previous)
                if facts:
                    self.audit.setdefault("repairs", []).append(dict(path=location, facts=facts))
                    retained.extend(f["statement"] for f in facts)
            previous = ""
        if not retained and parts:
            return WITHHELD
        return "".join(retained)

    def _sentence(self, path, value):
        self.audit["sentences"] += 1
        checks = self.checker(self.wm, value) if isinstance(value, str) else [(None, "invalid_format")]
        blocked = False
        for field, status in checks:
            evidence = self.wm.metadata.evidence.get(field)
            self.audit["checks"].append(dict(path=path, field=field, result=status,
                                             source=evidence["kind"] if evidence else (
                                                 "computed" if field and ("@" in field or field == "cash_to_profit")
                                                 else ("core" if field else None))))
            self.audit["checked"] += 1
            if status == "consistent":
                self.audit["consistent"] += 1
            else:
                blocked = True
        if blocked:
            self.audit["withheld"] += 1
            return WITHHELD
        return value

    def items(self, path, values):
        if not isinstance(values, list):
            return [self.text(path, None)]
        reviewed = [self.text(f"{path}[{i}]", item) for i, item in enumerate(values)]
        return [item for item in reviewed if item != WITHHELD]

    def dimensions(self):
        for key, da in self.wm.dimension_results.items():
            if key.startswith("_"):
                continue
            da.raw_response = ""
            da.summary = self.text(key+".summary", da.summary)
            da.key_findings = self.items(key+".key_findings", da.key_findings)
            da.risk_flags = self.items(key+".risk_flags", da.risk_flags)
            da.confidence = _confidence(da.confidence)
            if da.sentiment not in SENTIMENTS:
                da.sentiment = "neutral"
            if isinstance(da.key_metrics, list):
                for i, metric in enumerate(da.key_metrics):
                    if isinstance(metric, dict) and "assessment" in metric:
                        metric["assessment"] = self.text(f"{key}.key_metrics[{i}].assessment", metric["assessment"])

    def synthesis(self, draft):
        if "_parse_error" in draft:
            return {"_parse_error": True}
        safe = {}
        for key in ("one_line_summary", "core_insight"):
            if key in draft:
                safe[key] = self.text("synthesis."+key, draft[key])
        for key in ("key_strengths", "key_weaknesses"):
            safe[key] = self.items("synthesis."+key, draft.get(key, []))
        risks = draft.get("ranked_risks", [])
        safe["ranked_risks"] = []
        for i, risk in enumerate(risks if isinstance(risks, list) else [None]):
            risk = risk if isinstance(risk, dict) else {}
            body = self.text(f"synthesis.ranked_risks[{i}].risk", risk.get("risk"))
            if body == WITHHELD:
                continue
            severity = risk.get("severity")
            source = risk.get("source_dimension")
            safe["ranked_risks"].append(dict(
                rank=len(safe["ranked_risks"])+1, risk=body,
                severity=severity if severity in ("high", "medium", "low") else "unknown",
                source_dimension=source if isinstance(source, str) and source in self.wm.dimension_results else "unknown"))
        overall = draft.get("overall_sentiment")
        safe["overall_sentiment"] = overall if overall in SENTIMENTS else "neutral"
        safe["overall_confidence"] = _confidence(draft.get("overall_confidence"))
        if self.audit["withheld"]:
            safe["overall_sentiment"] = "neutral"
            safe["overall_confidence"] = 0.0
        if safe.get("one_line_summary") == WITHHELD:
            facts = []
            ed = self.wm.extracted_data
            for name, label in (("revenue", "营收"), ("net_profit", "归母净利润"),
                                ("operating_cash_flow", "经营现金流")):
                amount = getattr(ed.core, name)
                if amount is not None and math.isfinite(amount) and name not in self.wm.metadata.evidence_audit.get("rejected", []):
                    facts.append(f"{label} {amount:,.2f} 亿元")
            safe["one_line_summary"] = ("原摘要已隐藏。按本期数据，" + "，".join(facts) + "。"
                                        if facts else "综合摘要未通过核验，已隐藏。")
            self.audit["summary_replaced"] = True
        # Never trust the model's self-reported verification rate.
        fc = self.wm.fact_check
        if fc:
            safe["fact_check_note"] = f"结构化指标通过 {fc.verified_count}/{fc.total_claims} 项。"
        return safe
