"""Page retrieval benchmark. Run against a disposable PostgreSQL database only."""
import hashlib
import json
import math
import os
import time
from datetime import date
from pathlib import Path
from statistics import mean

from sqlalchemy import text

from src.storage.filings import ingest
from src.storage.retrieval import MODES, search

ROOT = Path(__file__).parent
FILES = {
    "600519": ("贵州茅台", "annual", "2025-04-03/1222993920"),
    "000333": ("美的集团", "summary", "2025-03-29/1222951198"),
    "002594": ("比亚迪", "summary", "2025-03-25/1222881505"),
}


# Separate page probes defined after ranking rules were fixed. No model-generated answers.
PROBES = [
    ("600519", "研发费用变动的原因是什么？", 9),
    ("600519", "销售费用同比增加的原因是什么？", 11),
    ("000333", "董事会秘书的办公地址在哪里？", 2),
    ("000333", "H股超额配售权何时行使？", 8),
    ("002594", "弗迪租赁债券的到期日和利率是多少？", 5),
    ("002594", "2023年度权益分派何时实施完成？", 6),
]


def metrics(hits, sources):
    gold = set(sources)
    first = next((i for i, h in enumerate(hits, 1) if h in gold), None)
    return {**{f"recall@{k}": len(set(hits[:k]) & gold) / len(gold) for k in (1, 3, 5)},
            "mrr@5": 1 / first if first else 0,
            "citation_hit@1": int(first == 1), "all_sources@3": int(gold <= set(hits[:3]))}


def evaluate(engine, folder):
    manifest = []
    start = time.perf_counter()
    for code, (_, kind, path) in FILES.items():
        pdf = (folder / (path.split("/")[1] + ".pdf")).read_bytes()
        url = f"https://static.cninfo.com.cn/finalpage/{path}.PDF"
        pk = ingest(engine, pdf, code=code, report_year=2024, source_url=url, kind=kind, revision=1)
        with engine.connect() as db:
            pages = db.scalar(text("SELECT page_count FROM filings WHERE id=:pk"), {"pk": pk})
        manifest.append(dict(code=code, url=url, pages=pages, sha256=hashlib.sha256(pdf).hexdigest()))
    ingest_seconds = round(time.perf_counter()-start, 3)
    questions = (ROOT / "questions.json").read_bytes()
    cases = [q for q in json.loads(questions) if q["type"] <= 6]
    assert len(cases) == 50
    summary, rows = {}, []
    for mode in MODES:
        durations, results = [], []
        for q in cases:
            # Resolve companies by query text only. Gold URLs are used solely for scoring.
            codes = [c for c, (name, _, _) in FILES.items() if name in q["question"]]
            args = (engine, codes, 2024, q["question"])
            search(*args, mode=mode)
            for _ in range(3):
                begin = time.perf_counter()
                found = search(*args, mode=mode)
                durations.append((time.perf_counter()-begin)*1000)
            hits = [h["citation"] for h in found]
            scores = metrics(hits, q["sources"])
            rows.append(dict(id=q["id"], mode=mode, codes=codes, hits=hits, scores=scores,
                             latency_ms=[round(d, 3) for d in durations[-3:]]))
            results.append(scores)
        durations.sort()
        summary[mode] = {**{k: round(mean(r[k] for r in results), 4) for k in results[0]},
                         **{f"p{n}_ms": round(durations[math.ceil(len(durations)*n/100)-1], 3)
                            for n in (50, 95)}}
    probes = []
    for code, query, page in PROBES:
        found = search(engine, [code], 2024, query)
        probes.append(dict(code=code, query=query, expected_page=page, pages=[h["page"] for h in found]))
    blocked = sum(not search(engine, [code], 2024, "营业收入", as_of=date(2026, 1, 1)) for code in FILES)
    assert blocked == 3  # Archive files have no verified disclosure dates.
    return dict(files=manifest, probes=probes, questions_sha256=hashlib.sha256(questions).hexdigest(),
                ingest_seconds=ingest_seconds, cases=len(cases), repeats=3, unknown_date_blocked=blocked,
                paid_requests=0, model_tokens=0, infrastructure_cost=None, summary=summary, rows=rows)


# Use the project's socket-only pgserver fixtures, never FINAGENT_DATABASE_URL.
if __name__ != "__main__":
    from tests import test_postgres as fixtures
    cluster, pg = fixtures.cluster, fixtures.pg


def test_retrieval_benchmark(pg):
    result = evaluate(pg, Path(os.environ["FINAGENT_BENCH_PDFS"]))
    Path(os.environ["FINAGENT_BENCH_OUT"]).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result["summary"]))
