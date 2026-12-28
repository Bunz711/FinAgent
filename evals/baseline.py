"""Offline v4 workflow probes. Run as python -m evals.baseline."""
import argparse
import io
import json
import platform
import statistics
import subprocess
import tempfile
import time
from contextlib import redirect_stdout
from importlib.metadata import version
from pathlib import Path
from threading import Lock
from unittest.mock import patch

import pandas as pd
from langchain_core.messages import AIMessage

from src.data_fetcher import akshare_fetcher as fetcher
from src.graph import graph
from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import CoreFinancials, WorkingMemory
from src.prompts import DIMENSION_PROMPTS
from src.utils import run_store

CASES = {
    "normal": "五维及综合输出完整，五项数值正确，历史记录完整",
    "empty": "数据不足时不调用模型",
    "mismatch": "结构化增速错报被检出",
    "unknown": "未知字段单列为无法核验",
    "wrong_summary": "最终报告不能发布注入的错误增速",
    "timeout": "单维超时后保留其余四维，历史标明降级",
    "bad_json": "单维持续非法 JSON 后标明降级",
    "retry": "第一次 JSON 异常后能重试恢复",
    "future": "2022 年分析的成长性上下文不含 2023 年收入",
}
METRICS = {
    "growth": ("revenue_yoy", 0.125),
    "profitability": ("roe", 0.2),
    "financial_health": ("debt_ratio", 0.35),
    "operational_efficiency": ("operating_cash_flow", 15),
    "valuation": ("pe_ratio", 25),
}


def snapshot(case):
    wm = WorkingMemory()
    ed = wm.extracted_data
    ed.company_name, ed.stock_code, ed.fiscal_year = "合成样本", "600000", "2022"
    wm.report_meta.company_name = ed.company_name
    if case != "empty":
        ed.core = CoreFinancials(
            revenue=112.5, revenue_yoy=0.125, net_profit=11.25, net_profit_yoy=0.1,
            gross_margin=0.45, net_margin=0.1, roe=0.2, debt_ratio=0.35,
            operating_cash_flow=15, eps=1, current_ratio=2, pe_ratio=25,
        )
        ed.history_revenue = [{"year": "2021", "value": 100}, {"year": "2022", "value": 112.5}]
    if case == "future":
        rows = pd.DataFrame({"报告期": ["2021-12-31", "2022-12-31", "2023-12-31"],
                             "营业总收入": [100e8, 112.5e8, 9876e8]})
        with patch.object(fetcher, "_cached_fetch", return_value=rows):
            ed.history_revenue = fetcher._fetch_historical(ed.stock_code)[0]
        assert len(ed.history_revenue) >= 2
    return wm


class ScriptedModel:
    model_name = "offline"

    def __init__(self, case, synthesis=False):
        self.case, self.synthesis = case, synthesis
        self.calls = {}
        self.lock = Lock()
        self.future_seen = None

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        if self.synthesis:
            self.calls["summary"] = self.calls.get("summary", 0) + 1
            summary = "营收同比增长999%" if self.case == "wrong_summary" else "合成样本"
            return AIMessage(content=json.dumps({"one_line_summary": summary}))
        dim = next(k for k, (prompt, _) in DIMENSION_PROMPTS.items()
                   if prompt == messages[0].content)
        with self.lock:
            self.calls[dim] = attempt = self.calls.get(dim, 0) + 1
        field, value = METRICS[dim]
        if dim == "growth":
            self.future_seen = "9876" in messages[1].content.replace(",", "")
            if self.case == "timeout":
                raise TimeoutError("injected")
            if self.case == "bad_json" or (self.case == "retry" and attempt == 1):
                return AIMessage(content="invalid JSON")
            if self.case == "mismatch":
                value = 0.9
            if self.case == "unknown":
                field = "unmapped_metric"
        return AIMessage(content=json.dumps({
            "summary": dim, "key_metrics": [{"field": field, "name": field, "value": value}],
        }))


def probe(case, directory):
    a, b = ScriptedModel(case), ScriptedModel(case, True)
    trace = graph.PipelineTracer()
    trace._output_dir = directory
    wm = snapshot(case)
    with (patch.object(graph, "create_llm_a", return_value=a),
          patch.object(graph, "create_llm_b", return_value=b),
          patch.object(graph, "PipelineTracer", return_value=trace),
          patch.object(run_store, "_DB_PATH", directory / "history.db")):
        start = time.perf_counter()
        result = graph.run_analysis_on_wm(wm, AnalysisConfig(streaming_enabled=False))
        elapsed = round(1000 * (time.perf_counter() - start), 2)
        saved = run_store.get_run(result.metadata.run_id)
    report, status = saved["report_md"], saved["status"]
    fc = result.fact_check
    verified, mismatch, unknown = ((fc.verified_count, fc.mismatch_count, fc.unverifiable_count)
                                   if fc else (0, 0, 0))
    valid = sum(bool(getattr(result.dimension_results.get(k), "key_metrics", []))
                for k in METRICS)
    calls = a.calls | b.calls
    clean = valid == verified == 5 and "**一句话总结**: 合成样本" in report and status == "complete"
    wrong = "999%" in report
    passed = {
        "normal": clean and b.calls.get("summary") == 1 and "一句话总结" in report,
        "empty": not calls and result.data_quality.reliability == "insufficient",
        "mismatch": verified == 4 and mismatch == 1,
        "unknown": verified == 4 and unknown == 1,
        "wrong_summary": verified == 5 and bool(b.calls) and "一句话总结" in report and not wrong,
        "timeout": a.calls.get("growth") == 1 and valid == 4 and status in ("partial", "degraded"),
        "bad_json": a.calls.get("growth", 0) > 1 and valid == 4 and status in ("partial", "degraded"),
        "retry": clean and a.calls.get("growth", 0) > 1,
        "future": a.future_seen is False and valid == 5,
    }[case]
    return dict(case=case, passed=passed, ms=elapsed, valid_dimensions=valid,
                verified=verified, mismatch=mismatch, unverifiable=unknown,
                calls=calls, stored_status=status, wrong_summary_published=wrong,
                future_in_prompt=a.future_seen, warnings=len(result.checklist_warnings))


def source_commit(root: Path):
    """Do not attribute an extracted source archive to a parent repository."""
    if not (root / ".git").exists():
        return None
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--out", type=Path, default=Path("evals/latest.json"))
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    rows = []
    for _ in range(args.repeat):
        for case in CASES:
            with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
                rows.append(probe(case, Path(tmp)))
    results = dict(mode="offline", python=platform.python_version(),
                   packages={p: version(p) for p in ("langgraph", "langchain-core", "akshare")},
                   commit=source_commit(Path(__file__).resolve().parents[1]),
                   repeat=args.repeat, cost=None, tokens=None, criteria=CASES, runs=rows)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    for case in CASES:
        group = [r for r in rows if r["case"] == case]
        median = statistics.median(r["ms"] for r in group)
        print(case, sum(r["passed"] for r in group), "/", args.repeat, median, "ms", group[0])
    if args.strict and not all(r["passed"] for r in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
