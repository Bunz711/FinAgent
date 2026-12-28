"""Post-hoc stress set. One selected derived claim per real draft, scored in isolation."""

import json
from pathlib import Path

from evals.phase35.experiment import prediction, sample
from src.graph.narrative import legacy_inspect, staged_review
from src.models.analysis_context import AnalysisConfig

ARCHIVE = Path(__file__).resolve().parents[2] / "docs/architecture/phase-3.5"
# Reference values computed from the disclosure rows, rounded here to five decimals.
# Gold refers to the amount in the surrounding paragraph, not to qualitative judgments.
EXAMPLES = [
    ("665.93 亿元对净利润 747.34 亿元的覆盖约 89.1%", 89.1069),
    ("经营现金流对净利润的覆盖倍数约0.89倍（即约89.1%）", 0.89107),
    ("现金/净利润覆盖倍数约为 89.1%", 89.1069),
    ("二者比值约 1.07 倍", 1.07232),
    ("经营现金流对净利润的覆盖倍数约1.07倍", 1.07232),
    ("现金流对利润的覆盖倍数约 1.07 倍", 1.07232),
    ("579.03 亿元对净利润 337.20 亿元的覆盖倍数约 1.72 倍", 1.71716),
    ("比营收同比增速 8.18% 高出约 5.9 个百分点", 5.92161),
    ("覆盖倍数约 1.72 倍", 1.71716),
    ("现金流对净利润的覆盖倍数约1.57倍", 1.57021),
    ("利润增速高于营收增速约4.9个百分点", 4.84836),
    ("利润增速快于营收约4.85个百分点", 4.84836),
    ("现金回款对利润的覆盖倍数约为 5.6 倍", 5.64982),
    ("现金流对利润的覆盖倍数为约 5.65 倍", 5.64982),
    ("经营现金流对净利润的覆盖倍数约 5.65 倍", 5.64982),
    ("2022-2024年营收CAGR为35.4%", 35.37085),
    ("年复合增速约55.7%", 55.61767),
    ("经营现金流对净利润的覆盖倍数约 3.3 倍", 3.31527),
    ("现金/净利润覆盖倍数约1.94倍", 1.94361),
    ("净现比约 1.94 倍", 1.94361),
    ("比营收增速 7.93% 高出约 10.5 个百分点", 10.47413),
    ("两年营收CAGR仅约0.1%", 0.04636),
    ("而利润端两年复合增速约14.6%", 14.59934),
    ("两年复合约 14.6%", 14.59934),
    ("2022-2024年营收CAGR约8.4%", 8.35499),
    ("两年复合增速约 12.8%", 12.86547),
    ("两年营收 CAGR 约 8.4%", 8.35499),
]


def diagnostic():
    inputs = (ARCHIVE / "inputs.jsonl").read_text().splitlines()
    for index, (line, (text, ref)) in enumerate(zip(inputs, EXAMPLES, strict=True), 1):
        if text not in line:
            raise ValueError(index)
        run = json.loads(line)["run"]
        code, y, _ = run.split("-")
        wm = sample(code, int(y))
        draft = {"one_line_summary": text}
        review = staged_review(wm, AnalysisConfig(), draft)
        yield dict(
            run=run,
            text=text,
            reference=ref,
            gold="contradicted" if index in (11, 17, 22, 26) else "supported",
            legacy=prediction(legacy_inspect(wm, text)),
            local_alias=prediction(review.checker(wm, text)),
        )


if __name__ == "__main__":
    for row in diagnostic():
        print(json.dumps(row, ensure_ascii=False))
