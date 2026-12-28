"""Score frozen reports without network access."""
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median

ROOT = Path(__file__).parent
FOLDER = ROOT/"annual-v1"


def read(path):
    return json.loads(path.read_text())


def audit(folder):
    stats = read(folder/"usage.json")
    result = read(folder/"result.json")
    trace = read(next(folder.glob("trace*.json")))
    spans = [s for s in trace["spans"] if s["type"] == "llm"]
    calls = stats["calls"]
    usage = [c["usage"] for c in calls]
    assert all(c["model"] == "deepseek-flash" for c in calls)
    assert Counter((u["prompt_tokens"], u["completion_tokens"]) for u in usage) == Counter(
        (s["input_tokens"], s["output_tokens"]) for s in spans)
    assert stats["provider"] == stats["tracer"] == stats["memory"] == result["metadata"]["total_tokens"]
    assert f'总 Token 消耗: {stats["provider"]}*' in (folder/"output.md").read_text()
    total_in = sum(u["prompt_tokens"] for u in usage)
    hit = sum(u["prompt_cache_hit_tokens"] for u in usage)
    out = sum(u["completion_tokens"] for u in usage)
    assert total_in+out == stats["provider"]
    # 2026-12-22, Beijing 12:xx off-peak CNY prices, per million.
    return dict(report=folder.name, seconds=stats["seconds"], calls=len(calls),
                first_content_s=min(c["first_content_s"] for c in calls if "first_content_s" in c),
                input=total_in, cached=hit, output=out, total=total_in+out,
                reasoning=sum(u["completion_tokens_details"]["reasoning_tokens"] for u in usage),
                cny=(hit*0.02+total_in-hit+4*out)/1e6)


def main():
    for path, checksum in read(FOLDER/"manifest.json").items():
        if hashlib.sha256((ROOT/path).read_bytes()).hexdigest() != checksum:
            raise ValueError(f"{path} changed. Re-review before scoring.")
    reports = [audit(d) for d in sorted(FOLDER.iterdir()) if d.is_dir()]
    reviews = read(FOLDER/"review.json")
    scores = []
    for q in read(ROOT/"questions.json"):
        t = q["type"]
        if t in (1, 2):
            dims = read(FOLDER/q["report"]/"result.json")["dimension_results"]
            vals = [m for m in dims["growth"]["key_metrics"] if m["field"] == q["rule"]]
            passed = bool(vals) and all(abs(float(v["value"])-q["expected"]) <= 0.010001
                                        and v["unit"] == ("亿元" if t == 1 else "%") for v in vals)
            status, evidence = ("pass" if passed else "fail"), vals
        elif t in (4, 5):
            status, evidence = "unsupported", "单公司快照无跨公司或原文页码接口"
        else:
            status, evidence = reviews[q["id"]]
        scores.append(dict(id=q["id"], report=q["report"], status=status, evidence=evidence))
    result = dict(reports=reports, scores=scores, totals=Counter(s["status"] for s in scores),
                  median_s=median(r["seconds"] for r in reports),
                  sums={k:sum(r[k] for r in reports) for k in
                        ("calls","input","output","total","cached","reasoning","cny")})
    (FOLDER/"scores.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print(result["totals"],result["sums"],result["median_s"])
    print([s["id"] for s in scores if s["status"]=="fail"])


if __name__ == "__main__":
    main()
