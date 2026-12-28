"""Pair all arms on identical pre-publication sentences. Only --live calls DeepSeek."""

import argparse
import copy
import hashlib
import json
import math
import time
from collections import Counter
from pathlib import Path
from statistics import median

from dotenv import dotenv_values

from evals.phase35.claims import FIXTURE
from evals.phase35.generate import sample
from evals.v11.batch import CASES
from src.graph import claim_review as cr
from src.graph.narrative import NarrativeReview, legacy_inspect, staged_review
from src.models.working_memory import DimensionAnalysis

ARMS = ("legacy", "rules", "hybrid", "local_alias")
GOLD = ("supported", "contradicted", "insufficient")


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def prediction(checks):
    if checks and all(s == "consistent" for _, s in checks):
        return "supported"
    return "contradicted" if any(s == "mismatch" for _, s in checks) else "insufficient"


def metrics(rows, arm):
    matrix = {k: Counter(r[arm] for r in rows if r["gold"] == k) for k in GOLD}
    tp = matrix["supported"]["supported"]
    released = sum(c["supported"] for c in matrix.values())
    return dict(
        n=len(rows),
        matrix=matrix,
        accuracy=sum(matrix[k][k] for k in GOLD) / len(rows),
        precision=tp / released if released else None,
        recall=tp / sum(matrix["supported"].values()),
        unsafe=released - tp,
    )


def cost(usage):
    hits = usage["prompt_cache_hit_tokens"]
    misses = usage["prompt_cache_miss_tokens"]
    output = usage["completion_tokens"]
    if hits + misses != usage["prompt_tokens"] or hits + misses + output != usage["total_tokens"]:
        raise ValueError("Usage mismatch")
    return Counter(
        hit=hits,
        miss=misses,
        output=output,
        tokens=hits + misses + output,
        calls=1,
        peak_cny=(0.04 * hits + 2 * misses + 8 * output) / 1e6,
    )


def live_client():
    from openai import OpenAI

    env = dotenv_values(".env")
    url = env["LLM_B_BASE_URL"]
    if url != "https://api.deepseek.com" or env["LLM_B_MODEL"] != "deepseek-flash":
        raise ValueError("Expected DeepSeek Flash")
    return OpenAI(api_key=env["LLM_B_API_KEY"], base_url=url, max_retries=0, timeout=30)


class Judge:
    def __init__(self, cache, client=None):
        self.cache, self.client = cache, client
        self.calls = []

    def __call__(self, texts):
        signature = hashlib.sha256(dump([cr.PROMPT, texts]).encode()).hexdigest()
        if self.client:
            start = time.perf_counter()
            answer = self.client.chat.completions.create(
                model="deepseek-flash",
                temperature=0,
                max_tokens=512,
                extra_body={"thinking": {"type": "disabled"}},
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": cr.PROMPT},
                    {"role": "user", "content": json.dumps(texts, ensure_ascii=False)},
                ],
            )
            record = dict(
                key=signature,
                seconds=time.perf_counter() - start,
                usage=answer.usage.model_dump(),
                output=answer.choices[0].message.content,
                model=answer.model,
            )
            with self.cache.open("a") as file:
                print(dump(record), file=file)
        else:
            record = next(self.cache)
            if record["key"] != signature:
                raise ValueError("Replay drift")
        self.calls.append(record)
        return record["output"]


def label_trial(judge):
    labels = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
    for code, year in CASES:
        wm = sample(code, year)
        group = [r for r in labels if r["id"].startswith(f"{code}-{year}-")]
        candidates = {}
        for r in group:
            text = r["text"]
            r["legacy"] = prediction(legacy_inspect(wm, text))
            r["rules"] = prediction(cr.inspect(wm, text, legacy_inspect, collect=candidates))
        decisions, status = cr.resolve(candidates, judge)
        if status != "ok":
            raise ValueError(status)
        for r in group:
            for arm, answers in [("hybrid", decisions), ("local_alias", candidates)]:
                r[arm] = prediction(cr.inspect(wm, r["text"], legacy_inspect, answers))
    return labels


def reconcile(path, usage):
    """Order-independent matching because the five dimension calls run concurrently."""
    trace = json.loads(next(path.glob("trace_*.json")).read_text())
    provider = []
    for call in usage["calls"]:
        if call["http"] != 200 or call["model"] != "deepseek-flash":
            raise ValueError("Unexpected provider response")
        u = call["usage"]
        provider.append(
            (
                u["prompt_tokens"],
                u["completion_tokens"],
                u["prompt_cache_hit_tokens"],
                u["completion_tokens_details"]["reasoning_tokens"],
            )
        )
    spans = [
        (
            s["input_tokens"],
            s["output_tokens"],
            s["metadata"]["cached_tokens"],
            s["metadata"]["reasoning_tokens"],
        )
        for s in trace["spans"]
        if s["type"] == "llm"
    ]
    if trace["missing_usage"] or Counter(provider) != Counter(spans):
        raise ValueError("Per-request usage mismatch")
    return dict(provider=provider, trace=spans, report_tokens=usage["memory"])


def prepare(root):
    for code, year in CASES:
        for rep in range(1, 4):
            path = root / f"{code}-{year}-{rep}"
            raw = json.loads((path / "raw.json").read_text())
            usage = json.loads((path / "usage.json").read_text())
            if (
                not usage["provider"]
                or usage["provider"] != usage["tracer"]
                or usage["tracer"] != usage["memory"]
            ):
                raise ValueError("Missing usage or tracer mismatch")
            if len(raw["dimension_results"]) != 5 or not raw["draft"].get("one_line_summary"):
                raise ValueError("Incomplete draft")
            # Keep only the fields checked by NarrativeReview. No traces, credentials or raw responses.
            for dim in raw["dimension_results"].values():
                dim.pop("raw_response", None)
                dim["key_metrics"] = [
                    {"assessment": m["assessment"]} for m in dim["key_metrics"] if "assessment" in m
                ]
            yield dict(
                run=path.name,
                seconds=usage["seconds"],
                accounting=reconcile(path, usage),
                cost=sum((cost(c["usage"]) for c in usage["calls"]), Counter()),
                **raw,
            )


local = cr.local_labels


def trial(row, arm, judge):
    code, y, _ = row["run"].split("-")
    wm = sample(code, int(y))
    wm.dimension_results = {
        k: DimensionAnalysis(**copy.deepcopy(v)) for k, v in row["dimension_results"].items()
    }
    draft = row["draft"]

    def review(data=None):
        if arm == "legacy":
            return NarrativeReview(wm, legacy_inspect)
        if arm == "rules":
            return NarrativeReview(wm)
        return staged_review(wm, None, data, judge if arm == "hybrid" else local)

    start = time.perf_counter()
    review().dimensions()
    review(draft).synthesis(draft)
    elapsed = time.perf_counter() - start
    a = wm.metadata.narrative_audit
    if any(c["status"] not in ("ok", "empty") for c in a.get("classification", [])):
        raise ValueError("Review failed")
    return dict(
        sentences=a["sentences"],
        withheld=a["withheld"],
        replaced=int(a.get("summary_replaced", False)),
        ms=elapsed * 1000,
    )


def times(seq):
    return {"p50": median(seq), "p95": sorted(seq)[math.ceil(0.95 * len(seq)) - 1]}


def run(inputs, judge, out):
    expected = {f"{c}-{y}-{i}" for c, y in CASES for i in (1, 2, 3)}
    if len(inputs) != len(expected) or {r["run"] for r in inputs} != expected:
        raise ValueError("Expected the full paired cohort")
    for row in inputs:
        audit = row["accounting"]
        if sorted(audit["provider"]) != sorted(audit["trace"]):
            raise ValueError("Trace drift")
        hit = sum(c[2] for c in audit["provider"])
        miss = sum(c[0] - c[2] for c in audit["provider"])
        output = sum(c[1] for c in audit["provider"])
        totals = row["cost"]
        if (
            (hit, miss, output, len(audit["provider"]))
            != tuple(totals[k] for k in ("hit", "miss", "output", "calls"))
            or hit + miss + output != audit["report_tokens"]
            or totals["tokens"] != audit["report_tokens"]
            or not math.isclose(totals["peak_cny"], (0.04 * hit + 2 * miss + 8 * output) / 1e6)
        ):
            raise ValueError("Cost drift")
    labels = label_trial(judge)
    boundary = len(judge.calls)
    rows = []
    for sample_row in inputs:
        before = len(judge.calls)
        result = {arm: trial(sample_row, arm, judge) for arm in ARMS}
        calls = judge.calls[before:]
        rows.append(
            dict(
                run=sample_row["run"],
                generation=sample_row["seconds"],
                extra_s=sum(c["seconds"] for c in calls),
                **result,
            )
        )
    if len(rows) != 27:
        raise ValueError("Missing runs")
    scores = {
        part: {
            arm: metrics([r for r in labels if part == "all" or r["split"] == part], arm)
            for arm in ARMS
        }
        for part in ("dev", "test", "all")
    }
    reports = {}
    for arm in ARMS:
        totals = {
            key: sum(r[arm][key] for r in rows) for key in ("sentences", "withheld", "replaced")
        }
        reports[arm] = dict(
            **totals,
            retention=1 - totals["withheld"] / totals["sentences"],
            review_ms=times([r[arm]["ms"] for r in rows]),
        )
    stats = dict(
        scores=scores,
        reports=reports,
        generation_s=times([r["generation"] for r in rows]),
        extra_s=times([r["extra_s"] for r in rows]),
        generation=sum((Counter(r["cost"]) for r in inputs), Counter()),
        assertions=sum((cost(c["usage"]) for c in judge.calls[:boundary]), Counter()),
        report_review=sum((cost(c["usage"]) for c in judge.calls[boundary:]), Counter()),
    )
    (out / "scores.json").write_text(json.dumps(stats, indent=2) + "\n")
    (out / "runs.jsonl").write_text("".join(dump(r) + "\n" for r in rows))
    (out / "decisions.jsonl").write_text(
        "".join(dump({k: r[k] for k in ("id", *ARMS)}) + "\n" for r in labels)
    )
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--live", type=Path)
    group.add_argument("--replay", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir()
    if args.live:
        inputs = list(prepare(args.live))
        (args.out / "inputs.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in inputs)
        )
        judge = Judge(args.out / "answers.jsonl", live_client())
    else:
        inputs = [
            json.loads(line) for line in (args.replay / "inputs.jsonl").read_text().splitlines()
        ]
        judge = Judge(
            iter(
                json.loads(line)
                for line in (args.replay / "answers.jsonl").read_text().splitlines()
            )
        )
    run(inputs, judge, args.out)
